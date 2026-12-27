"""From captured samples to chunk files on disk.

:class:`TakeWriter` owns one thread per take. The capture side only calls
:meth:`TakeWriter.put`, which never blocks: no disk, encoder or network work
happens on an audio thread.

The open chunk is appended to ``<output_dir>/.parts/<stem>_<NN>.pcm`` as raw
samples while it is being recorded, with a JSON file beside it describing the
take. When the chunk is full (or flushed, or the take stops) it is encoded to
its final format. If the process dies, :func:`recover_parts` turns what is left
in ``.parts`` into normal chunks at the next start.
"""

from __future__ import annotations

import datetime
import json
import os
import queue
import subprocess
import tempfile
import threading
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import numpy as np
import soundfile as sf
from loguru import logger

PARTS_DIR = ".parts"
_FORMATS = {"flac": "FLAC", "wav": "WAV", "ogg": "OGG"}


# --------------------------------------------------------------------------- ownership

# Files in ``.parts`` and the outbox name the process (and instance) that is
# working on them, so a restart only adopts what nobody owns any more.
_LIVE: set = set()
_LIVE_LOCK = threading.Lock()


def _start_time(pid: int) -> str:
    """Kernel start time of *pid* ("" when it is gone): tells a reused pid apart."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        return stat.rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return ""


def new_owner() -> str:
    """A token for work this process holds until :func:`release_owner`."""
    pid = os.getpid()
    token = f"{pid}:{_start_time(pid)}:{uuid.uuid4().hex[:8]}"
    with _LIVE_LOCK:
        _LIVE.add(token)
    return token


def release_owner(token: str) -> None:
    with _LIVE_LOCK:
        _LIVE.discard(token)


def owner_alive(token: str) -> bool:
    parts = str(token or "").split(":")
    if len(parts) != 3 or not parts[0].isdigit():
        return False
    pid = int(parts[0])
    started = _start_time(pid)
    if not started or started != parts[1]:
        return False
    if pid == os.getpid():
        with _LIVE_LOCK:
            return token in _LIVE
    return True


def write_json(path: Path, data: dict) -> None:
    """Atomic replace, so a crash never leaves half a file."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


# --------------------------------------------------------------------------- encoding


def encode(path: Path, samples: np.ndarray, rate: int, file_format: str) -> None:
    """Write int16 mono *samples* to *path*."""
    fmt = file_format.lower()
    if fmt == "mp3":
        _encode_mp3(path, samples, rate)
        return
    subtype = None if fmt == "ogg" else "PCM_16"
    data: Any = samples.astype(np.float32) / 32768.0 if fmt == "ogg" else samples
    sf.write(str(path), data, rate, format=_FORMATS.get(fmt), subtype=subtype)


def _encode_mp3(path: Path, samples: np.ndarray, rate: int) -> None:
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        wav = tmp.name
    try:
        sf.write(wav, samples, rate, subtype="PCM_16")
        subprocess.run(
            ["ffmpeg", "-i", wav, "-codec:a", "libmp3lame", "-b:a", "192k", "-y", str(path)],
            check=True, capture_output=True, text=True,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("MP3 encoding needs the ffmpeg command line tool") from exc
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"ffmpeg MP3 encoding failed: {exc.stderr}") from exc
    finally:
        Path(wav).unlink(missing_ok=True)


# --------------------------------------------------------------------------- take writer


@dataclass
class TakeMeta:
    """What a chunk needs to reach its session, even after a crash."""

    stem: str  # file stem and S3 folder of this take
    session: str  # session name in queue messages (the label, else the stem)
    rate: int
    file_format: str
    conversation_id: Optional[str] = None
    label: Optional[str] = None
    job_config: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ChunkFile:
    index: int
    path: str
    started_at: str
    duration_sec: float = 0.0
    error: Optional[str] = None


def unique_stem(output_dir: Path, stem: str) -> str:
    """*stem*, or ``stem-2``… when an earlier take already used that name."""
    base = Path(output_dir)

    def taken(name: str) -> bool:
        return any(base.glob(f"{name}_[0-9]*.*")) or any((base / PARTS_DIR).glob(f"{name}_[0-9]*.*"))

    candidate, n = stem, 1
    while taken(candidate):
        n += 1
        candidate = f"{stem}-{n}"
    return candidate


class TakeWriter:
    """Chunk files of one take, written on their own thread, in order."""

    def __init__(
        self,
        meta: TakeMeta,
        output_dir: str,
        chunk_s: float,
        *,
        first_index: int = 1,
        on_closing: Optional[Callable[[ChunkFile], None]] = None,
        on_closed: Optional[Callable[[ChunkFile], None]] = None,
        on_audio: Optional[Callable[[np.ndarray, int], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.meta = meta
        self.output_dir = Path(output_dir)
        self.parts = self.output_dir / PARTS_DIR
        self.parts.mkdir(parents=True, exist_ok=True)
        self.chunk_samples = max(1, int(chunk_s * meta.rate))
        self.total_samples = 0
        self.chunk_count = first_index - 1
        self._next_index = first_index
        self._on_closing = on_closing
        self._on_closed = on_closed
        self._on_audio = on_audio
        self._on_error = on_error
        self._failing = False
        self._owner = new_owner()
        self._queue: "queue.SimpleQueue" = queue.SimpleQueue()
        self._chunk: Optional[ChunkFile] = None
        self._fh: Any = None
        self._written = 0
        self._pending = 0  # samples queued or in the open chunk: is there anything to flush?
        self._count_lock = threading.Lock()
        self._closed = False
        self._thread = threading.Thread(target=self._run, name="take-writer", daemon=True)
        self._thread.start()

    # -- capture side: never blocks ------------------------------------------------

    def put(self, samples: np.ndarray) -> None:
        if self._closed or not samples.size:
            return
        with self._count_lock:
            self._pending += int(samples.size)
        self._queue.put(("audio", samples))

    def silence(self, seconds: float) -> None:
        """Fill a capture gap, so the audio stays aligned with the notes."""
        n = int(max(0.0, seconds) * self.meta.rate)
        if self._closed or not n:
            return
        with self._count_lock:
            self._pending += n
        self._queue.put(("silence", n))

    def flush(self) -> bool:
        """Close the open chunk early. False when it is empty."""
        with self._count_lock:
            if self._closed or not self._pending:
                return False
            self._pending = 0
        self._queue.put(("flush", None))
        return True

    def close(self, timeout: float = 60.0) -> bool:
        """Finish the last chunk. True once every chunk is on disk."""
        if not self._closed:
            self._closed = True
            self._queue.put(("close", None))
        self._thread.join(timeout=timeout)
        return not self._thread.is_alive()

    @property
    def total_sec(self) -> float:
        return self.total_samples / self.meta.rate if self.meta.rate else 0.0

    # -- writer thread -------------------------------------------------------------

    def _run(self) -> None:
        try:
            while True:
                kind, value = self._queue.get()
                try:
                    if kind == "audio":
                        self._append(value)
                        self._failing = False
                        self._tap(value)
                    elif kind == "silence":
                        left = value
                        while left > 0:
                            n = min(left, self.meta.rate)
                            self._append(np.zeros(n, dtype=np.int16))
                            left -= n
                    elif kind == "flush":
                        self._finish()
                    elif kind == "close":
                        self._finish()
                        return
                except Exception as exc:  # noqa: BLE001 - the take must go on
                    if not self._failing:  # once per outage, not ten times a second
                        self._failing = True
                        logger.error(f"recorder: writing audio failed: {exc}")
                        if self._on_error is not None:
                            self._on_error(str(exc))
                    if kind == "close":
                        return
        finally:
            release_owner(self._owner)

    def _tap(self, samples: np.ndarray) -> None:
        if self._on_audio is None:
            return
        try:
            self._on_audio(samples, self.meta.rate)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"audio tap failed: {exc}")

    def _part(self, index: int, ext: str) -> Path:
        return self.parts / f"{self.meta.stem}_{index:02}.{ext}"

    def _open(self) -> None:
        index = self._next_index
        self._next_index += 1
        started = datetime.datetime.now().replace(microsecond=0).isoformat()
        path = self.output_dir / f"{self.meta.stem}_{index:02}.{self.meta.file_format}"
        self._chunk = ChunkFile(index=index, path=str(path), started_at=started)
        write_json(self._part(index, "json"), {
            "owner": self._owner, "take": asdict(self.meta), "chunk": asdict(self._chunk),
        })
        # Unbuffered: a killed process loses only what is still in the queue.
        self._fh = open(self._part(index, "pcm"), "wb", buffering=0)
        self._written = 0

    def _append(self, samples: np.ndarray) -> None:
        start = 0
        while start < samples.size:
            if self._fh is None:
                self._open()
            room = self.chunk_samples - self._written
            piece = samples[start:start + room]
            self._fh.write(np.ascontiguousarray(piece, dtype=np.int16).tobytes())
            self._written += int(piece.size)
            start += int(piece.size)
            if self._written >= self.chunk_samples:
                with self._count_lock:
                    self._pending = max(0, self._pending - self._written)
                self._finish()

    def _finish(self) -> None:
        chunk, fh = self._chunk, self._fh
        self._chunk, self._fh = None, None
        if chunk is None or fh is None:
            return
        fh.close()
        written, self._written = self._written, 0
        self.total_samples += written
        self.chunk_count = chunk.index
        chunk.duration_sec = written / self.meta.rate
        if self._on_closing is not None:
            self._on_closing(chunk)
        try:
            finish_part(self._part(chunk.index, "pcm"), chunk, self.meta)
        except Exception as exc:  # noqa: BLE001
            # The raw samples stay in .parts and are retried at the next start.
            logger.error(f"recorder: encoding {chunk.path} failed: {exc}")
            chunk.error = str(exc)
        if self._on_closed is not None:
            self._on_closed(chunk)
        # Last: until here a crash still finds the chunk through its description.
        if chunk.error is None:
            self._part(chunk.index, "json").unlink(missing_ok=True)


def finish_part(pcm: Path, chunk: ChunkFile, meta: TakeMeta) -> None:
    samples = np.fromfile(str(pcm), dtype=np.int16)
    encode(Path(chunk.path), samples, meta.rate, meta.file_format)
    pcm.unlink(missing_ok=True)


@dataclass
class Recovered:
    meta: TakeMeta
    chunks: List[ChunkFile]


def recover_parts(output_dir: Path) -> List[Recovered]:
    """Turn the open chunks of dead processes into chunk files."""
    parts = Path(output_dir) / PARTS_DIR
    takes: Dict[str, Recovered] = {}
    if not parts.is_dir():
        return []
    for info in sorted(parts.glob("*.json")):
        try:
            raw = json.loads(info.read_text(encoding="utf-8"))
            meta = TakeMeta(**raw["take"])
            chunk = ChunkFile(**raw["chunk"])
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"recorder: cannot read {info.name}: {exc}")
            continue
        if owner_alive(str(raw.get("owner") or "")):
            continue
        pcm = info.with_suffix(".pcm")
        size = pcm.stat().st_size if pcm.is_file() else 0
        if size < 2:  # nothing recorded, or encoded just before the crash
            pcm.unlink(missing_ok=True)
            info.unlink(missing_ok=True)
            if not Path(chunk.path).is_file():
                continue
            chunk.duration_sec = float(sf.info(chunk.path).duration)
        else:
            chunk.duration_sec = (size // 2) / meta.rate
            chunk.error = None
            try:
                finish_part(pcm, chunk, meta)
            except Exception as exc:  # noqa: BLE001
                logger.error(f"recorder: recovering {pcm.name} failed: {exc}")
                continue
            info.unlink(missing_ok=True)
        logger.warning(f"recorder: recovered {chunk.duration_sec:.0f} s of audio in {chunk.path}")
        takes.setdefault(meta.stem, Recovered(meta, [])).chunks.append(chunk)
    return list(takes.values())
