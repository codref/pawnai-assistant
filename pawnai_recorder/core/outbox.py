"""Deliver finished chunks: upload to S3, then queue the transcript jobs.

One JSON file per take in ``<output_dir>/.outbox`` holds everything that is
still to be sent. It is updated after every step, so nothing depends on the
process staying alive: a failed upload is retried with a growing delay, and
after a restart delivery goes on where it stopped.

Order is guaranteed. Chunks go out by index, the closing job only after all of
them, and a later take of the same session waits for the earlier one. A step
that succeeded right before a crash may run twice (same S3 key, same job).
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from loguru import logger

from .jobs import DIARIZE_PER_CHUNK, chunk_payload, closing_payloads, diarize_mode_of
from .writer import ChunkFile, TakeMeta, new_owner, owner_alive, release_owner, write_json

OUTBOX_DIR = ".outbox"
BACKOFF_S = (5.0, 15.0, 30.0, 60.0, 120.0, 300.0)
RESCAN_S = 15.0

Listener = Callable[[dict], None]


class Outbox:
    def __init__(
        self,
        output_dir: str,
        uploader: Any,
        producer: Callable[[], Any],
        *,
        recording_logger: Any = None,
        on_change: Optional[Callable[[], None]] = None,
        backoff: Sequence[float] = BACKOFF_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.root = Path(output_dir) / OUTBOX_DIR
        self.uploader = uploader
        self._producer = producer
        self._log = recording_logger
        self._on_change = on_change
        self._backoff = tuple(backoff)
        self._clock = clock
        self._owner = new_owner()
        self._lock = threading.RLock()
        self._takes: Dict[str, dict] = {}
        self._retry: Dict[str, tuple] = {}  # stem -> (failures, not before)
        self._listeners: Dict[str, Listener] = {}
        self._wake = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._next_scan = 0.0

    # ------------------------------------------------------------------ producer side

    def listen(self, stem: str, fn: Listener) -> None:
        """Chunk updates of one take (``{index, status, error, …}``)."""
        with self._lock:
            self._listeners[stem] = fn

    def add_chunk(
        self, meta: TakeMeta, chunk: ChunkFile, notes: Sequence[dict] = (), shots: Sequence[dict] = (),
    ) -> None:
        with self._lock:
            take = self._take(meta)
            take["chunks"] = [c for c in take["chunks"] if c["index"] != chunk.index]
            take["chunks"].append({
                "index": chunk.index, "path": chunk.path, "started_at": chunk.started_at,
                "duration_sec": chunk.duration_sec, "notes": list(notes), "shots": list(shots),
                "key": None, "uri": None, "queued": False, "lost": False,
            })
            take["chunks"].sort(key=lambda c: c["index"])
            self._save(take)
        self._kick()

    def close_take(self, meta: TakeMeta, notes: Sequence[dict] = (), shots: Sequence[dict] = ()) -> None:
        """No more chunks: the closing job may go once everything is uploaded."""
        with self._lock:
            take = self._takes.get(meta.stem)
            if take is None:
                return
            take["closed"] = True
            take["notes"] = take["notes"] + list(notes)
            take["shots"] = take["shots"] + list(shots)
            self._save(take)
        self._kick()

    def pending(self) -> dict:
        """What is still to be sent, for the HUD."""
        with self._lock:
            chunks = [c for t in self._takes.values() for c in t["chunks"]]
            waiting = [c for c in chunks if not c["key"] and not c["lost"]]
            error = next((t["error"] for t in self._takes.values() if t.get("error")), None)
            due = [when for _n, when in self._retry.values()]
            return {
                "takes": len(self._takes),
                "chunks_total": len(chunks),
                "chunks_waiting": len(waiting),
                "error": error,
                "retry_in_sec": round(max(0.0, min(due) - self._clock()), 1) if due and error else None,
            }

    # ------------------------------------------------------------------ lifecycle

    def start(self) -> None:
        with self._lock:
            if self._thread is not None or self._stop.is_set():
                return
            self._thread = threading.Thread(target=self._run, name="recorder-outbox", daemon=True)
            self._thread.start()

    def adopt(self, *, unfinished: bool = False) -> None:
        """Take over records nobody works on (previous run, or a reloaded recorder).

        A take that was never closed is only adopted with *unfinished* (at startup,
        after :func:`~.writer.recover_parts`): it is closed as it is.
        """
        if not self.root.is_dir():
            return
        for path in sorted(self.root.glob("*.json")):
            with self._lock:
                if path.stem in self._takes:
                    continue
                try:
                    take = json.loads(path.read_text(encoding="utf-8"))
                    TakeMeta(**take["take"])
                    alive = owner_alive(str(take.get("owner") or ""))
                except FileNotFoundError:
                    continue
                except Exception as exc:  # noqa: BLE001
                    logger.warning(f"outbox: cannot read {path.name}: {exc}")
                    continue
                if alive or not (take.get("closed") or unfinished):
                    continue
                take["owner"] = self._owner
                take["closed"] = True
                self._takes[path.stem] = take
                self._save(take)
                logger.info(f"outbox: resuming delivery of {path.stem}")
        self._kick()

    def drain(self, timeout: float) -> bool:
        """Wait until everything is delivered. False on timeout."""
        with self._lock:
            if not self._takes:
                return True
        self._kick()
        return self._idle.wait(timeout)

    def close(self, drain_s: float = 0.0) -> None:
        if drain_s > 0:
            self.drain(drain_s)
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is None:
            release_owner(self._owner)
        elif thread is not threading.current_thread():
            thread.join(timeout=2.0)  # a running upload ends on its own, then lets go

    # ------------------------------------------------------------------ worker

    def _kick(self) -> None:
        with self._lock:
            if self._takes:
                self._idle.clear()
        self.start()
        self._wake.set()

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                if self._clock() >= self._next_scan:
                    self._next_scan = self._clock() + RESCAN_S
                    self.adopt()
                self._wake.clear()
                progressed = self._pass()
                with self._lock:
                    if not self._takes:
                        self._idle.set()
                if not progressed:
                    self._wake.wait(self._sleep_s())
        except Exception:  # noqa: BLE001
            logger.exception("outbox worker failed")
        finally:
            release_owner(self._owner)

    def _sleep_s(self) -> float:
        with self._lock:
            due = [when - self._clock() for _n, when in self._retry.values()]
        return max(0.05, min([RESCAN_S, *due]))

    def _pass(self) -> bool:
        """One step for every take that is due. True when something was sent."""
        with self._lock:
            stems = sorted(self._takes, key=lambda s: self._takes[s]["created"])
        progressed = False
        blocked = set()  # sessions with an earlier take still to deliver
        for stem in stems:
            if self._stop.is_set():
                break
            with self._lock:
                take = self._takes.get(stem)
                if take is None:
                    continue
                session = take["take"]["session"]
                _n, not_before = self._retry.get(stem, (0, 0.0))
            if session in blocked:
                continue
            if self._clock() >= not_before:
                try:
                    progressed = self._step(take) or progressed
                    with self._lock:
                        if self._retry.pop(stem, None) is not None:
                            take["error"] = None
                except Exception as exc:  # noqa: BLE001
                    self._failed(take, exc)
            with self._lock:
                if stem in self._takes:
                    blocked.add(session)
        return progressed

    def _step(self, take: dict) -> bool:
        """Deliver the next thing of *take*. Raises when it did not work."""
        meta = TakeMeta(**take["take"])
        producer = self._producer()
        for chunk in list(take["chunks"]):
            if chunk["lost"]:
                continue
            if not chunk["key"]:
                if not Path(chunk["path"]).is_file():
                    logger.error(f"outbox: {chunk['path']} is gone, skipping it")
                    chunk["lost"] = True
                    self._save(take)
                    self._emit(take, chunk, "upload_failed", "file is missing", retrying=False)
                    return True
                key = self.uploader.upload_file(
                    local_path=chunk["path"], session_id=meta.stem, conversation_id=meta.conversation_id,
                )
                bucket = getattr(self.uploader, "bucket", "")
                chunk["key"], chunk["uri"] = key, f"s3://{bucket}/{key}" if bucket else key
                self._save(take)
                self._log_chunk(meta, chunk)
                self._emit(take, chunk, "uploaded")
                logger.info(f"Uploaded {chunk['uri']}")
                return True
            if self._upload_shots(take, meta, chunk["shots"]):
                return True
            if producer is not None and not chunk["queued"] and diarize_mode_of(meta.job_config) == DIARIZE_PER_CHUNK:
                producer.publish(chunk_payload(
                    meta.session, chunk["uri"], meta.job_config, chunk["notes"], chunk["shots"],
                ))
                chunk["queued"] = True
                self._save(take)
                self._emit(take, chunk, "diarize_published")
                return True
        if not take["closed"]:
            return False
        if self._upload_shots(take, meta, take["shots"]):
            return True
        if producer is not None:
            done = [c for c in take["chunks"] if c["uri"]]
            jobs = closing_payloads(
                meta.session, [c["uri"] for c in done], meta.job_config,
                [n for c in done for n in c["notes"]], [s for c in done for s in c["shots"]],
                take["notes"], take["shots"],
            )
            if take["jobs_sent"] < len(jobs):
                producer.publish(jobs[take["jobs_sent"]])
                take["jobs_sent"] += 1
                self._save(take)
                return True
        with self._lock:
            self._takes.pop(meta.stem, None)
            self._listeners.pop(meta.stem, None)
            self._retry.pop(meta.stem, None)
            self._file(meta.stem).unlink(missing_ok=True)
        self._changed()
        return True

    def _upload_shots(self, take: dict, meta: TakeMeta, shots: List[dict]) -> bool:
        """Upload the screenshots of the next message that are still only local."""
        sent = False
        for shot in shots:
            path = shot.get("_file")
            if not path:
                continue
            if Path(path).is_file():
                key = self.uploader.upload_file(
                    local_path=path, session_id=meta.stem, conversation_id=meta.conversation_id,
                )
                bucket = getattr(self.uploader, "bucket", "")
                shot["s3_uri"] = f"s3://{bucket}/{key}" if bucket else key
            del shot["_file"]
            self._save(take)
            sent = True
        return sent

    def _failed(self, take: dict, exc: Exception) -> None:
        stem = take["take"]["stem"]
        with self._lock:
            failures = self._retry.get(stem, (0, 0.0))[0] + 1
            delay = self._backoff[min(failures, len(self._backoff)) - 1]
            self._retry[stem] = (failures, self._clock() + delay)
            take["error"] = str(exc) or type(exc).__name__
        logger.warning(f"outbox: {stem}: {take['error']} (retry in {delay:.0f} s)")
        waiting = next((c for c in take["chunks"] if not c["key"] and not c["lost"]), None)
        if waiting is not None:
            self._emit(take, waiting, "upload_failed", take["error"], retrying=True)
        else:
            self._changed()

    # ------------------------------------------------------------------ helpers

    def _take(self, meta: TakeMeta) -> dict:
        take = self._takes.get(meta.stem)
        if take is None:
            path = self._file(meta.stem)
            if path.is_file():  # recovery: the crashed run had started delivering
                try:
                    take = json.loads(path.read_text(encoding="utf-8"))
                    take["owner"] = self._owner
                except Exception:  # noqa: BLE001
                    take = None
        if take is None:
            take = {
                "owner": self._owner, "created": time.time(), "take": dict(vars(meta)), "chunks": [],
                "closed": False, "notes": [], "shots": [], "jobs_sent": 0, "error": None,
            }
        self._takes[meta.stem] = take
        return take

    def note_ids(self, stem: str) -> set:
        with self._lock:
            take = self._takes.get(stem) or {}
            notes: List[dict] = [n for c in take.get("chunks", []) for n in c["notes"]] + take.get("notes", [])
            return {n.get("id") for n in notes}

    def _file(self, stem: str) -> Path:
        return self.root / f"{stem}.json"

    def _save(self, take: dict) -> None:
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            write_json(self._file(take["take"]["stem"]), take)

    def _emit(self, take: dict, chunk: dict, status: str, error: Optional[str] = None, retrying: bool = False) -> None:
        with self._lock:
            fn = self._listeners.get(take["take"]["stem"])
        if fn is not None:
            try:
                fn({
                    "index": chunk["index"], "file_path": chunk["path"], "status": status,
                    "duration_sec": chunk["duration_sec"], "s3_object_key": chunk["key"],
                    "error": error, "retrying": retrying,
                })
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"Chunk listener failed: {exc}")
        self._changed()

    def _changed(self) -> None:
        if self._on_change is not None:
            try:
                self._on_change()
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"outbox listener failed: {exc}")

    def _log_chunk(self, meta: TakeMeta, chunk: dict) -> None:
        if self._log is None:
            return
        self._log.write_chunk(
            session_id=meta.stem, chunk_index=chunk["index"], file_path=chunk["path"],
            started_at=chunk["started_at"], duration_sec=chunk["duration_sec"],
            s3_object_key=chunk["key"], s3_uploaded=True,
        )
