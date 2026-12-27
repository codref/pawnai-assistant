"""Live recording session shared by the CLI window and the status-bar icon.

:class:`RecordingSession` owns start/stop, force-flush, notes, and screenshots.
Audio comes from either :class:`~pawnai_recorder.core.recording.MicrophoneStream`
or :class:`SinkCapture` (a PulseAudio monitor read with ``parec``). Both hand their
samples to a :class:`~pawnai_recorder.core.writer.TakeWriter`; finished chunks are
uploaded and queued by the :class:`~pawnai_recorder.core.outbox.Outbox`.
"""

from __future__ import annotations

import datetime
import queue
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Callable, Optional

import numpy as np
from loguru import logger

from .capture import PulseSource
from .config import AppConfig
from .jobs import (
    AttachmentTracker,
    Note,
    Shot,
    format_session_offset,
    iso_now,
    new_attachment_id,
    resolve_diarize_mode,
)
from .log import RecordingLogger
from .outbox import Outbox
from .processing import LevelTrace, apply_gain, calculate_db_level, peak_bins
from .recording import MicrophoneStream
from .s3_upload import S3Uploader
from .writer import ChunkFile, TakeMeta, TakeWriter, recover_parts, unique_stem

SILENCE_PEAK = 33  # int16 peak (about -60 dBFS): below it nothing is being said


def format_stamp(
    timestamp_format: str,
    datetime_format: str,
    device_id,
    now: Optional[datetime.datetime] = None,
) -> str:
    """Build the session/chunk stem from the configured templates."""
    if now is None:
        now = datetime.datetime.now()
    ts = now.strftime(datetime_format)
    dev = device_id if device_id is not None else "default"
    return timestamp_format.format(ts=ts, device_id=dev)


def open_uploader(
    upload_enabled: bool,
    config: Optional[AppConfig] = None,
) -> Optional[S3Uploader]:
    """Build an S3 uploader from the recorder YAML, or return ``None``."""
    if not upload_enabled:
        return None
    try:
        app_config = config if config is not None else AppConfig()
        s3_config = app_config.get_s3_config()
        if not s3_config:
            logger.warning("S3 upload disabled: no `s3` config found in .pawnai-recorder.yml")
            return None
        return S3Uploader.from_dict(s3_config)
    except Exception as exc:
        logger.warning(f"S3 upload disabled: {exc}")
        return None


class SinkCapture:
    """Record a PulseAudio/PipeWire monitor source (see :class:`PulseSource`)."""

    def __init__(
        self,
        monitor_source: str,
        rate: int,
        output_dir: str,
        gain: float,
        timestamp_format: str,
        datetime_format: str,
        make_writer: Callable[..., TakeWriter],
        on_lost: Optional[Callable[[str], None]] = None,
        on_restored: Optional[Callable[[float], None]] = None,
        before_reconnect: Optional[Callable[[], None]] = None,
        **source_options,
    ) -> None:
        self._monitor = monitor_source
        self._rate = rate
        self._output_dir = output_dir
        self._gain = gain
        self._make_writer = make_writer
        self._on_restored = on_restored
        self._session_id = unique_stem(
            Path(output_dir), format_stamp(timestamp_format, datetime_format, "default")
        )
        self._source = PulseSource(
            monitor_source, rate, self._on_audio,
            on_lost=on_lost, on_restored=self._restored, before_reconnect=before_reconnect,
            **source_options,
        )
        self._early: list = []  # audio that arrives before the writer exists
        self._early_lock = threading.Lock()
        self._db = 0.0
        self.level_trace = LevelTrace()
        self.writer: Optional[TakeWriter] = None

    @property
    def session_id(self) -> str:
        return self._session_id

    def get_current_db_level(self) -> float:
        return self._db

    def start_recording(self) -> dict:
        Path(self._output_dir).mkdir(parents=True, exist_ok=True)
        self._source.start()  # raises when nothing can be recorded from it
        writer = self._make_writer(self._session_id, self._rate, self._monitor, None)
        with self._early_lock:
            for samples in self._early:
                writer.put(samples)
            self._early = []
            self.writer = writer
        return {
            "session_id": self._session_id,
            "device_name": self._monitor,
            "device_id": None,
            "sample_rate": self._rate,
            "output_dir": self._output_dir,
        }

    def stop_recording(self) -> None:
        gap = self._source.gap_s()
        self._source.stop()
        if self.writer is None:
            return
        self.writer.silence(gap)
        if not self.writer.close():
            raise RuntimeError("the last chunk is still being written")

    def force_flush(self) -> bool:
        """Close the open chunk early. False when it is empty."""
        return self.writer is not None and self.writer.flush()

    def _restored(self, gap: float) -> None:
        if self.writer is not None:
            self.writer.silence(gap)
        if self._on_restored is not None:
            self._on_restored(gap)

    def _on_audio(self, samples: np.ndarray) -> None:
        if self._gain != 1.0:
            samples = np.frombuffer(apply_gain(samples.tobytes(), self._gain), dtype=np.int16)
        self._db = calculate_db_level(samples.tobytes())
        self.level_trace.push(peak_bins(samples, self._rate))
        with self._early_lock:
            if self.writer is None:
                self._early.append(samples)
                return
        self.writer.put(samples)


def _iso(moment: Optional[datetime.datetime]) -> Optional[str]:
    return moment.replace(microsecond=0).isoformat() if moment is not None else None


class RecordingSession:
    """One process that can start and stop takes without exiting.

    Stopping a take returns as soon as its last chunk is on disk. Uploads and
    queue messages belong to the :class:`~pawnai_recorder.core.outbox.Outbox`,
    which goes on in the background and survives a restart. :attr:`state` is
    ``starting``, ``recording``, ``stopping``, ``delivering`` or ``idle``.
    """

    close_drain_s = 60.0  # how long close() waits for uploads (a CLI run ends with it)

    def __init__(
        self,
        *,
        output_dir: str,
        rate: int,
        chunk_size: int,
        file_format: str,
        gain: float,
        device_id: Optional[int],
        sink: Optional[str],
        conversation_id: Optional[str],
        upload_enabled: bool,
        verbose: bool,
        timestamp_format: str,
        datetime_format: str,
        session_label: Optional[str],
        recording_logger: RecordingLogger,
        queue_producer,
        queue_job_config: dict,
        screenshot_output: Optional[str] = None,
        screenshot_every: Optional[float] = None,
        app_config: Optional[AppConfig] = None,
    ) -> None:
        self.output_dir = output_dir if output_dir.endswith("/") else output_dir + "/"
        self.rate = rate
        self.chunk_size = chunk_size
        self.file_format = file_format
        self.gain = gain
        self.device_id = device_id
        self.sink = sink
        self.conversation_id = conversation_id
        self.upload_enabled = upload_enabled
        self.verbose = verbose
        self.timestamp_format = timestamp_format
        self.datetime_format = datetime_format
        self.session_label = session_label
        self.recording_logger = recording_logger
        self.queue_producer = queue_producer
        self.queue_job_config = queue_job_config
        self.screenshot_output = screenshot_output
        self.screenshot_every = screenshot_every

        self._uploader = open_uploader(upload_enabled, app_config)
        self._attachments = AttachmentTracker()
        self.outbox: Optional[Outbox] = None
        if self._uploader is not None:
            self.outbox = Outbox(
                self.output_dir, self._uploader, lambda: self.queue_producer,
                recording_logger=recording_logger, on_change=self._notify,
            )
        self._state = "idle"
        self._writer: Optional[TakeWriter] = None
        self._source_lost_at: Optional[float] = None
        self._gaps: list = []  # [{"at_sec", "duration_sec"}] of the open session
        self._last_sound = 0.0
        self._taps: list = []
        # Runs before a lost sink is reopened (the service recreates combined_io).
        self.before_reconnect: Optional[Callable[[], None]] = None
        self._backend = None
        self._info: Optional[dict] = None
        self._session_id = ""
        self._chunks: dict = {}
        # Bumped by each new session so late chunk callbacks from the previous
        # recording's backend (a final upload still running) are ignored.
        self._generation = 0
        self._state_lock = threading.Lock()
        self._running = threading.Event()
        self._take_started: Optional[float] = None
        self._recorded_sec = 0.0
        self._chunk_wall_start: Optional[datetime.datetime] = None
        self._chunk_count = 0
        self._take_first_chunk = 1
        self._take_started_wall: Optional[datetime.datetime] = None
        self._shot_index = 0
        self._shot_stop: Optional[threading.Event] = None
        self._shot_thread: Optional[threading.Thread] = None
        self._last_error: Optional[str] = None
        self._listeners: list = []
        self.ambient = None  # AmbientMonitor, when ``recorder.ambient`` is on
        self.request_quit: Optional[Callable[[], None]] = None
        # PortAudio is opened and closed on one owner thread: the main thread for
        # the CLI, a dedicated thread when PAWN hosts the recorder in-process
        # (:meth:`bind_audio_thread`). Other threads enqueue work; the owner drains it.
        self._audio_ops: queue.Queue = queue.Queue()
        self._audio_owner: threading.Thread = threading.main_thread()
        Path(self.output_dir).mkdir(parents=True, exist_ok=True)

    @property
    def is_recording(self) -> bool:
        return self._running.is_set()

    @property
    def state(self) -> str:
        if self._state != "idle":
            return self._state
        if self._running.is_set():
            return "recording"
        if self.outbox is not None and self.outbox.pending()["takes"]:
            return "delivering"
        return "idle"

    def recover(self) -> None:
        """Pick up what an earlier run left: open chunks and undelivered takes."""
        for found in recover_parts(Path(self.output_dir)):
            meta = found.meta
            for chunk in found.chunks:
                self.recording_logger.write_chunk(
                    session_id=meta.stem, chunk_index=chunk.index, file_path=chunk.path,
                    started_at=chunk.started_at, duration_sec=chunk.duration_sec,
                )
                if self.outbox is not None:
                    self.outbox.add_chunk(meta, chunk)
            if self.outbox is not None:
                known = self.outbox.note_ids(meta.stem)
                notes = [n for n in self.recording_logger.notes_of(meta.stem) if n["id"] not in known]
                self.outbox.close_take(meta, notes)
        if self.outbox is not None:
            self.outbox.adopt(unfinished=True)

    def add_tap(self, fn: Callable[[np.ndarray, int], None]) -> None:
        """``fn(int16 samples, rate)`` for the audio of every take, on the writer
        thread: it must return quickly."""
        if fn not in self._taps:
            self._taps.append(fn)

    def remove_tap(self, fn: Callable[[np.ndarray, int], None]) -> None:
        if fn in self._taps:
            self._taps.remove(fn)

    @property
    def screenshots_enabled(self) -> bool:
        return self.screenshot_output is not None

    @property
    def diarize_mode(self) -> str:
        return resolve_diarize_mode(self.queue_job_config, None)

    def session_value(self) -> str:
        """Label sent in queue messages (explicit label, else the file session id)."""
        if self.session_label is not None:
            return self.session_label
        return self._session_id

    def elapsed_sec(self) -> float:
        """Seconds of audio in this session, across pause/resume."""
        if self._running.is_set() and self._take_started is not None:
            return self._recorded_sec + (time.monotonic() - self._take_started)
        return self._recorded_sec

    def db_level(self) -> float:
        if self._backend is None:
            return 0.0
        return float(self._backend.get_current_db_level())

    def level_peaks_since(self, seq: int) -> tuple[int, list]:
        """Waveform envelope (linear 0..1 peaks, 20/s) captured after cursor *seq*."""
        trace = getattr(self._backend, "level_trace", None)
        if trace is None:
            return seq, []
        return trace.since(seq)

    def subscribe(self, callback: Callable[[], None]) -> None:
        self._listeners.append(callback)

    def unsubscribe(self, callback: Callable[[], None]) -> None:
        try:
            self._listeners.remove(callback)
        except ValueError:
            pass

    def snapshot(self) -> dict:
        notes, shots = self._attachments.snapshot()
        with self._state_lock:
            chunks = [self._chunks[key] for key in sorted(self._chunks)]
        info = self._info or {}
        return {
            "recording": self.is_recording,
            "session_id": self._session_id,
            "session_label": self.session_value(),
            "elapsed_sec": self.elapsed_sec(),
            "db": self.db_level(),
            "diarize_mode": self.diarize_mode,
            "chunks": chunks,
            "notes": [note.to_payload() for note in notes],
            "screenshots": [shot.to_payload() for shot in shots],
            "screenshots_enabled": self.screenshots_enabled,
            "last_error": self._last_error,
            "device_name": info.get("device_name", ""),
            "output_dir": self.output_dir,
            # For live clients (PAWN HUD): where this take's chunks start, and the
            # open chunk's progress, so a reconnecting client can redraw without replay.
            "take_first_chunk": self._take_first_chunk,
            "take_started_at": _iso(self._take_started_wall),
            "chunk_size_sec": self.chunk_size,
            "chunk_started_at": _iso(self._chunk_wall_start) if self.is_recording else None,
            "chunk_elapsed_sec": self._chunk_elapsed() if self.is_recording else 0.0,
            "pending_uploads": sum(1 for c in chunks if c.get("status") == "saving"),
            "ambient": self.ambient.summary() if self.ambient is not None else None,
            "state": self.state,
            "source": self._source_state(),
            "delivery": self.outbox.pending() if self.outbox is not None else None,
        }

    def _source_state(self) -> dict:
        """Is audio arriving? ``lost_sec`` counts while it is not."""
        now = time.monotonic()
        lost = self._source_lost_at if self.is_recording else None
        return {
            "ok": lost is None,
            "lost_sec": round(now - lost, 1) if lost is not None else 0.0,
            "silent_sec": round(now - self._last_sound, 1) if self.is_recording and lost is None else 0.0,
            "gaps": list(self._gaps),
        }

    def _on_write_error(self, reason: str) -> None:
        self._last_error = f"audio is not being saved: {reason}"
        self._notify()

    def _on_source_lost(self, reason: str) -> None:
        self._source_lost_at = time.monotonic()
        self._last_error = f"no audio from the source: {reason}"
        self._notify()

    def _on_source_restored(self, gap: float) -> None:
        self._source_lost_at = None
        self._last_sound = time.monotonic()
        self._last_error = None
        self._gaps.append({"at_sec": round(max(0.0, self.elapsed_sec() - gap), 1), "duration_sec": round(gap, 1)})
        if self.is_recording and gap >= 1.0:
            # In the transcript too: a hole there must not read as silence.
            self.add_note(f"[audio lost for {gap:.0f} s]")
        self._notify()

    def _on_take_audio(self, samples: np.ndarray, rate: int) -> None:
        if samples.size and int(np.abs(samples.astype(np.int32)).max()) > SILENCE_PEAK:
            self._last_sound = time.monotonic()
        for tap in list(self._taps):
            try:
                tap(samples, rate)
            except Exception as exc:
                logger.debug(f"audio tap failed: {exc}")

    def _chunk_elapsed(self) -> float:
        if self._chunk_wall_start is None:
            return 0.0
        now = datetime.datetime.now().astimezone()
        return max(0.0, (now - self._chunk_wall_start).total_seconds())

    def bind_audio_thread(self, thread: Optional[threading.Thread] = None) -> None:
        """Make *thread* (default: the caller) the one that drains audio ops."""
        self._audio_owner = thread or threading.current_thread()

    def drain_audio_ops(self) -> None:
        """Run queued start/stop/flush on the audio owner thread."""
        while True:
            try:
                fn, box, done = self._audio_ops.get_nowait()
            except queue.Empty:
                break
            try:
                box["result"] = fn()
            except Exception as exc:
                box["exc"] = exc
            finally:
                done.set()
        check = getattr(self._backend, "check", None)
        if check is not None and self.is_recording:
            check()  # PortAudio watchdog: may only reopen the device on this thread

    def _on_audio_thread(self, fn):
        if threading.current_thread() is self._audio_owner:
            return fn()
        box: dict = {}
        done = threading.Event()
        self._audio_ops.put((fn, box, done))
        if not done.wait(timeout=120):
            raise TimeoutError("audio operation timed out")
        if "exc" in box:
            raise box["exc"]
        return box.get("result")

    def start(self, new_session: bool = False) -> dict:
        """Open the audio backend and begin a new take. No-op if already recording.

        ``new_session`` starts from a clean slate (elapsed counter, notes,
        screenshots, chunk list); otherwise the take resumes the running
        session (pause/resume) and keeps them.
        """
        return self._on_audio_thread(lambda: self._start_impl(new_session))

    def _start_impl(self, new_session: bool = False) -> dict:
        if self._running.is_set():
            return dict(self._info or {})
        if new_session:
            self._reset_for_new_session()

        # Resuming keeps notes and earlier chunks. Android does the same: a new
        # file stem, and the chunk index continues so the name does not collide.
        self._last_error = None
        self._source_lost_at = None
        self._writer = None
        self._state = "starting"
        self._notify()
        try:
            self._backend = self._open_backend()
            self._session_id = self._backend.session_id
            self._info = self._backend.start_recording()
        except Exception as exc:
            self._last_error = str(exc)
            self._backend = None
            self._writer = None
            self._state = "idle"
            self._notify()
            raise
        if self._writer is not None:
            meta = self._writer.meta
            self.recording_logger.write_session_start(
                session_id=meta.stem,
                conversation_id=meta.conversation_id,
                device_id=self._info.get("device_id"),
                device_name=self._info.get("device_name") or "",
                sample_rate=meta.rate,
                channels=1,
                format=meta.file_format,
                session_label=meta.label,
            )
        self._chunk_wall_start = datetime.datetime.now().astimezone()
        self._take_started_wall = self._chunk_wall_start
        self._take_first_chunk = self._chunk_count + 1
        self._take_started = time.monotonic()
        self._last_sound = self._take_started
        self._running.set()
        self._state = "idle"  # is_recording says the rest
        self._start_shot_timer()
        self._notify()
        return dict(self._info)

    def _reset_for_new_session(self) -> None:
        # A fresh tracker, not a cleared one: a chunk of the previous take may
        # still be closing with the old one.
        self._attachments = AttachmentTracker()
        with self._state_lock:
            self._generation += 1
            self._chunks = {}
            self._chunk_count = 0
        self._recorded_sec = 0.0
        self._shot_index = 0
        self._take_first_chunk = 1
        self._gaps = []

    def stop(self) -> None:
        """Finish the last chunk and hand the take to the outbox."""
        self._on_audio_thread(self._stop_impl)

    def _stop_impl(self) -> None:
        if not self._running.is_set():
            return
        self._state = "stopping"
        self._notify()
        try:
            # Finish an in-flight periodic capture before the take is closed
            # so that screenshot is included in the closing payload.
            self._stop_shot_timer()
            if self._take_started is not None:
                self._recorded_sec += time.monotonic() - self._take_started
                self._take_started = None
            if self._backend is not None:
                self._backend.stop_recording()
        finally:
            self._running.clear()
            self._source_lost_at = None
            self._close_take()
            self._state = "idle"
            self._notify()

    def _close_take(self) -> None:
        writer, self._writer = self._writer, None
        if writer is None:
            return
        self.recording_logger.write_session_end(
            session_id=writer.meta.stem,
            total_duration_sec=writer.total_sec,
            chunk_count=writer.chunk_count,
        )
        if self.outbox is not None:
            notes, shots = self._attachments.take_delta(with_files=True)
            self.outbox.close_take(writer.meta, notes, shots)

    def toggle(self) -> None:
        self._on_audio_thread(self._toggle_impl)

    def _toggle_impl(self) -> None:
        if self.is_recording:
            self._stop_impl()
        else:
            self._start_impl()

    def force_flush(self) -> bool:
        return bool(self._on_audio_thread(self._flush_impl))

    def _flush_impl(self) -> bool:
        if not self.is_recording or self._backend is None:
            return False
        return bool(self._backend.force_flush())

    def add_note(self, text: str) -> Optional[Note]:
        """Store a note for the open take and append it to the JSONL log."""
        cleaned = (text or "").strip()
        if not cleaned:
            return None
        if not self.is_recording:
            raise RuntimeError("not recording")
        offset = self.elapsed_sec()
        # Pawn reads `at` as an ISO time and places the note at (at - chunk start).
        # Anchoring on the current chunk start makes that difference the session
        # offset, not the offset inside this chunk. A bare MM:SS string is dropped.
        anchor = self._chunk_wall_start or datetime.datetime.now().astimezone()
        at_iso = (anchor + timedelta(seconds=offset)).replace(microsecond=0).isoformat()
        note = self._attachments.add_note(
            cleaned,
            at=at_iso,
            offset_sec=offset,
        )
        self.recording_logger.write_note(
            session_id=self._session_id,
            note_id=note.id,
            at=note.at,
            text=note.text,
        )
        self._notify()
        return note

    def take_screenshot(self, *, upload_now: bool = True) -> Shot:
        """Capture ``screenshot_output`` now and remember it for the payload.

        A shot that is not uploaded here (*upload_now* off, or the upload failed)
        is uploaded by the outbox before the message that carries it.
        """
        if not self.screenshots_enabled:
            raise RuntimeError("screen capture is not enabled")
        if not self.is_recording:
            raise RuntimeError("not recording")

        from pawnai_recorder.desktop.capture import capture_to

        self._shot_index += 1
        dest = Path(self.output_dir) / f"{self._session_id}_shot_{self._shot_index:02d}.png"
        try:
            capture_to(dest, output=self.screenshot_output or "")
        except Exception as exc:
            self._shot_index -= 1
            self._last_error = str(exc)
            self._notify()
            raise

        s3_key = None
        s3_uri = None
        if self._uploader is not None and (upload_now or self.outbox is None):
            try:
                s3_key = self._uploader.upload_file(
                    local_path=str(dest),
                    session_id=self._session_id,
                    conversation_id=self.conversation_id,
                )
                s3_uri = f"s3://{self._uploader.bucket}/{s3_key}"
            except Exception as exc:
                logger.warning(f"Screenshot upload failed: {exc}")
                if self.outbox is None:
                    self._last_error = f"screenshot upload failed: {exc}"

        shot = Shot(
            id=new_attachment_id(),
            at=iso_now(),
            s3_uri=s3_uri,
            output=self.screenshot_output or "",
            region=None,
            local_path=str(dest),
        )
        self._attachments.add_shot(shot)
        self.recording_logger.write_screenshot(
            session_id=self._session_id,
            shot_id=shot.id,
            at=shot.at,
            file_path=str(dest),
            output=shot.output,
            s3_object_key=s3_key,
            s3_uri=s3_uri,
        )
        self._notify()
        return shot

    def set_error(self, message: Optional[str]) -> None:
        self._last_error = message
        self._notify()

    def quit(self) -> None:
        """Ask the UI to exit. Falls back to :meth:`close` when no UI is attached."""
        if self.request_quit is not None:
            self.request_quit()
            return
        self.close()

    def close(self) -> None:
        """Stop an open take, give uploads a moment, and close the queue.

        What is not delivered by then stays in the outbox for the next start.
        """
        if self.is_recording:
            self.stop()
        if self.outbox is not None:
            self.outbox.close(drain_s=self.close_drain_s)
        producer = self.queue_producer
        self.queue_producer = None
        if producer is not None:
            producer.close()

    def _open_backend(self):
        if self.sink:
            monitor = self.sink if self.sink.endswith(".monitor") else f"{self.sink}.monitor"
            return SinkCapture(
                monitor_source=monitor,
                rate=self.rate,
                output_dir=self.output_dir,
                gain=self.gain,
                timestamp_format=self.timestamp_format,
                datetime_format=self.datetime_format,
                make_writer=self._make_writer,
                on_lost=self._on_source_lost,
                on_restored=self._on_source_restored,
                before_reconnect=self.before_reconnect,
            )
        return MicrophoneStream(
            rate=self.rate,
            output_dir=self.output_dir,
            chunk_size=self.chunk_size,
            device_id=self.device_id,
            gain_factor=self.gain,
            file_format=self.file_format,
            verbose=self.verbose,
            timestamp_format=self.timestamp_format,
            datetime_format=self.datetime_format,
            make_writer=self._make_writer,
            on_lost=self._on_source_lost,
            on_restored=self._on_source_restored,
        )

    def _make_writer(self, stem: str, rate: int, device_name: str, device_id: Optional[int]) -> TakeWriter:
        """Files, log and delivery for one take. The session name is fixed here:
        a late upload must not follow a label chosen for the next take."""
        meta = TakeMeta(
            stem=stem,
            session=self.session_label if self.session_label is not None else stem,
            rate=rate,
            file_format=self.file_format,
            conversation_id=self.conversation_id,
            label=self.session_label,
            job_config=dict(self.queue_job_config or {}),
        )
        update = self._chunk_callback()
        attachments = self._attachments

        def info(chunk: ChunkFile, status: str, error: Optional[str] = None) -> dict:
            return {
                "index": chunk.index, "file_path": chunk.path, "status": status,
                "duration_sec": chunk.duration_sec, "s3_object_key": None, "error": error,
            }

        def closed(chunk: ChunkFile) -> None:
            if chunk.error:
                update(info(chunk, "upload_failed", chunk.error))
                return
            self.recording_logger.write_chunk(
                session_id=stem, chunk_index=chunk.index, file_path=chunk.path,
                started_at=chunk.started_at, duration_sec=chunk.duration_sec,
            )
            if self.outbox is None:
                update(info(chunk, "saved"))
                return
            notes, shots = attachments.take_delta(with_files=True)
            self.outbox.add_chunk(meta, chunk, notes, shots)

        if self.outbox is not None:
            self.outbox.listen(stem, update)
        self._writer = TakeWriter(
            meta, self.output_dir, self.chunk_size,
            first_index=self._chunk_count + 1,
            on_closing=lambda chunk: update(info(chunk, "saving")),
            on_closed=closed,
            on_audio=self._on_take_audio,
            on_error=self._on_write_error,
        )
        return self._writer

    def _chunk_callback(self) -> Callable[[dict], None]:
        generation = self._generation

        def callback(info: dict) -> None:
            if generation == self._generation:
                self._on_chunk(info)

        return callback

    def _on_chunk(self, info: dict) -> None:
        index = int(info["index"])
        if info.get("status") == "saving":
            self._chunk_wall_start = datetime.datetime.now().astimezone()
        with self._state_lock:
            self._chunks[index] = dict(info)
            if index > self._chunk_count:
                self._chunk_count = index
        self._notify()

    def _notify(self) -> None:
        for callback in list(self._listeners):
            try:
                callback()
            except Exception as exc:
                logger.debug(f"Session listener failed: {exc}")

    def _start_shot_timer(self) -> None:
        every = self.screenshot_every
        if not self.screenshots_enabled or not every or every <= 0:
            return
        self._shot_stop = threading.Event()

        def _loop() -> None:
            assert self._shot_stop is not None
            while not self._shot_stop.wait(every):
                if not self.is_recording:
                    continue
                try:
                    self.take_screenshot(upload_now=False)  # Stop waits for this thread
                except Exception as exc:
                    logger.warning(f"Periodic screenshot failed: {exc}")

        self._shot_thread = threading.Thread(
            target=_loop, daemon=True, name="screenshot-timer",
        )
        self._shot_thread.start()

    def _stop_shot_timer(self) -> None:
        stop = self._shot_stop
        thread = self._shot_thread
        if stop is not None:
            stop.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=15)
        self._shot_stop = None
        self._shot_thread = None
