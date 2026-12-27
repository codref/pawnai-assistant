"""Ambient recording: listen all the time, keep only real conversations.

:class:`AmbientMonitor` reads one PulseAudio/PipeWire source with ``parec``
(16 kHz mono), runs a voice-activity probability on 40 ms frames and groups
speech into *candidates* with :class:`Segmenter`:

* a candidate **opens** once ``open_speech_s`` of speech falls inside the last
  ``open_window_s`` (the ``pre_roll_s`` before it is kept);
* it **closes** after ``close_gap_s`` of silence or at ``max_duration_s``;
  trailing silence is trimmed to ``tail_keep_s``;
* after ``check_after_s`` of speech its first minutes go to a *checker*
  (injected by PAWN: edge ASR + one LLM call) that answers
  ``{coherent, title, slug, reason}``.

Coherent candidates are **promoted** under a proposed name
(``amb-<yymmdd-HHMM>-<slug>``); nothing leaves the machine until the candidate
closes, so rename / discard are free until then. On close the chunks are
uploaded and one ``transcribe-diarize`` is published with ``kind: ambient``
and the same parameters as a manual take: ``queue.transcribe_diarize`` (every
key, see :func:`build_transcribe_diarize_payload`) and the closing
``chain_agent: {command: session_completed}`` (pawn-server skips item
extraction for ambient sessions but still resolves speakers). Chunks are
written like a manual take's: ``recording.rate``, ``recording.file_extension``,
``recording.chunk_size`` and the session gain; VAD and the coherence check run
on a 16 kHz copy.

Rejected / undecided candidates stay in ``output_dir`` (one JSON sidecar per
candidate next to its chunks) and can be promoted by hand; they are purged
after ``retention_days``. A manual take always wins: while the recorder is
recording, or while PAWN is in a voice turn (``busy`` probe), ambient audio is
dropped; a manual take also closes the open candidate.
"""

from __future__ import annotations

import datetime
import json
import re
import subprocess
import threading
import time
import unicodedata
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional

import numpy as np
from loguru import logger

from .capture import STALL_S, read_exact
from .jobs import CHAIN_AGENT_SESSION_COMPLETED, build_transcribe_diarize_payload
from .processing import WAVE_BINS_PER_SEC, LevelTrace

RATE = 16_000  # VAD / coherence-check rate (Silero, edge ASR)
FRAME = 640  # 40 ms @ 16 kHz (Silero frame)
FRAME_S = FRAME / RATE
SOUNDFILE_FORMATS = {"flac": "FLAC", "wav": "WAV", "ogg": "OGG", "mp3": "MP3"}
KIND = "ambient"

# Candidate states
LISTENING = "listening"  # open, not checked yet
CHECKING = "checking"
PROMOTED = "promoted"
REJECTED = "rejected"
UNDECIDED = "undecided"  # checker failed / unavailable: kept, promotable by hand
DISCARDED = "discarded"
PUBLISHED = "published"
FAILED = "failed"  # upload / publish failed: kept, promotable again

# Seconds between upload attempts of a kept conversation.
RETRY_S = (15.0, 60.0, 300.0, 900.0)

KEEP_STATES = (REJECTED, UNDECIDED, DISCARDED, FAILED)

Checker = Callable[[np.ndarray, int], Dict[str, Any]]
VadFn = Callable[[np.ndarray], float]


# --------------------------------------------------------------------------- settings


@dataclass
class AmbientSettings:
    enabled: bool = False
    source: str = ""  # pulse source; "" = combined_io.monitor when configured, else @DEFAULT_SOURCE@
    vad_threshold: float = 0.45  # same as the voice loop (vad.threshold)
    open_speech_s: float = 8.0
    open_window_s: float = 30.0
    pre_roll_s: float = 10.0
    close_gap_s: float = 120.0
    tail_keep_s: float = 2.0
    max_duration_s: float = 3 * 3600.0
    check_after_s: float = 90.0  # speech seconds before the coherence check
    check_max_audio_s: float = 180.0  # audio handed to the checker
    min_close_speech_s: float = 20.0  # closed before the check with less speech = rejected, no check
    chunk_s: float = 0.0  # 0 = recording.chunk_size (same chunks as a manual take)
    output_dir: str = ""  # "" = <recording.output_dir>/ambient
    retention_days: float = 3.0
    name_prefix: str = "amb"
    check_model: str = ""  # pawn-server model id for the coherence check; "" = its background model

    @classmethod
    def from_mapping(cls, raw: Any) -> "AmbientSettings":
        out = cls()
        if not isinstance(raw, dict):
            return out
        for key, default in asdict(out).items():
            if key not in raw or raw[key] is None:
                continue
            value = raw[key]
            try:
                if isinstance(default, bool):
                    value = bool(value)
                elif isinstance(default, float):
                    value = float(value)
                else:
                    value = str(value)
            except (TypeError, ValueError):
                logger.warning(f"recorder.ambient.{key}: bad value {value!r}, using {default!r}")
                continue
            setattr(out, key, value)
        return out


# --------------------------------------------------------------------------- segmenter


@dataclass
class SegEvent:
    kind: str  # "open" | "audio" | "check" | "close"
    audio: Optional[np.ndarray] = None
    reason: str = ""


class Segmenter:
    """Frame-driven VAD grouping. Pure: no I/O, no clock (frames are the clock)."""

    def __init__(self, s: AmbientSettings, rate: int = RATE) -> None:
        self.s = s
        self.rate = rate
        self._pre: Deque[np.ndarray] = deque(maxlen=max(1, int(s.pre_roll_s / FRAME_S)))
        self._window: Deque[bool] = deque(maxlen=max(1, int(s.open_window_s / FRAME_S)))
        self._window_speech = 0
        self.open = False
        self.speech_s = 0.0
        self.duration_s = 0.0
        self._silence: List[np.ndarray] = []
        self._checked = False

    def reset(self) -> None:
        self._pre.clear()
        self._window.clear()
        self._window_speech = 0
        self.open = False
        self.speech_s = 0.0
        self.duration_s = 0.0
        self._silence = []
        self._checked = False

    def feed(self, frame: np.ndarray, speech: bool) -> List[SegEvent]:
        if not self.open:
            return self._feed_idle(frame, speech)
        return self._feed_open(frame, speech)

    def close(self, reason: str) -> List[SegEvent]:
        """Force-close an open candidate (manual take, shutdown)."""
        if not self.open:
            return []
        return self._close(reason)

    def _feed_idle(self, frame: np.ndarray, speech: bool) -> List[SegEvent]:
        if len(self._window) == self._window.maxlen and self._window[0]:
            self._window_speech -= 1
        self._window.append(speech)
        self._window_speech += int(speech)
        self._pre.append(frame)
        if self._window_speech * FRAME_S < self.s.open_speech_s:
            return []
        self.open = True
        self._checked = False
        pre = np.concatenate(list(self._pre))
        self.duration_s = len(pre) / self.rate
        self.speech_s = self._window_speech * FRAME_S
        self._pre.clear()
        self._window.clear()
        self._window_speech = 0
        return [SegEvent("open"), SegEvent("audio", pre)]

    def _feed_open(self, frame: np.ndarray, speech: bool) -> List[SegEvent]:
        out: List[SegEvent] = []
        self.duration_s += FRAME_S
        if speech:
            self.speech_s += FRAME_S
            if self._silence:
                out.append(SegEvent("audio", np.concatenate(self._silence + [frame])))
                self._silence = []
            else:
                out.append(SegEvent("audio", frame))
            if not self._checked and self.speech_s >= self.s.check_after_s:
                self._checked = True
                out.append(SegEvent("check"))
        else:
            self._silence.append(frame)
            if len(self._silence) * FRAME_S >= self.s.close_gap_s:
                return out + self._close("silence")
        if self.duration_s >= self.s.max_duration_s:
            out += self._close("max_duration")
        return out

    def _close(self, reason: str) -> List[SegEvent]:
        out: List[SegEvent] = []
        keep = int(self.s.tail_keep_s / FRAME_S)
        if self._silence and keep > 0:
            out.append(SegEvent("audio", np.concatenate(self._silence[:keep])))
        out.append(SegEvent("close", reason=reason))
        self.open = False
        self._silence = []
        self._pre.clear()
        self._window.clear()
        self._window_speech = 0
        return out


# --------------------------------------------------------------------------- candidates


@dataclass
class Candidate:
    id: str
    started_at: str
    state: str = LISTENING
    label: Optional[str] = None
    title: str = ""
    reason: str = ""
    language: str = ""
    closed_at: Optional[str] = None
    close_reason: str = ""
    speech_s: float = 0.0
    duration_s: float = 0.0
    chunks: List[str] = field(default_factory=list)
    s3_keys: List[str] = field(default_factory=list)
    checks: int = 0
    error: Optional[str] = None
    kind: str = KIND

    @property
    def closed(self) -> bool:
        return self.closed_at is not None

    def public(self) -> Dict[str, Any]:
        d = asdict(self)
        d["closed"] = self.closed
        d["chunk_count"] = len(self.chunks)
        d.pop("s3_keys", None)
        return d


_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(text: str, max_len: int = 40) -> str:
    norm = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii").lower()
    slug = _SLUG_RE.sub("-", norm).strip("-")
    return slug[:max_len].rstrip("-")


_LABEL_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def clean_label(label: str) -> str:
    """Session labels end up in S3 keys and the diarize session id: keep them path-safe."""
    label = (label or "").strip()
    if _LABEL_RE.match(label):
        return label
    return slugify(label, 80)


def proposed_label(prefix: str, started: datetime.datetime, slug: str) -> str:
    stamp = started.strftime("%y%m%d-%H%M")
    slug = slugify(slug) if slug else ""
    return f"{prefix}-{stamp}-{slug}" if slug else f"{prefix}-{stamp}"


# --------------------------------------------------------------------------- VAD


def default_vad() -> VadFn:
    """Silero (openWakeWord bundle) when importable, else a simple energy gate."""
    try:
        from openwakeword.vad import VAD  # type: ignore

        vad = VAD()

        def silero(frame: np.ndarray) -> float:
            return float(vad.predict(frame, frame_size=FRAME))

        return silero
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"ambient: Silero VAD unavailable ({exc}); using an energy gate")

        def energy(frame: np.ndarray) -> float:
            rms = float(np.sqrt(np.mean(frame.astype(np.float64) ** 2))) if frame.size else 0.0
            dbfs = 20 * np.log10(rms / 32768) if rms > 0 else -120.0
            return float(min(1.0, max(0.0, (dbfs + 50.0) / 20.0)))  # -50 dBFS → 0, -30 → 1

        return energy


# --------------------------------------------------------------------------- monitor


class AmbientMonitor:
    """Always-on listener that turns conversations into ambient sessions.

    *session* is the :class:`~pawnai_recorder.core.session.RecordingSession`
    whose uploader, queue producer and logger are reused (and whose manual
    takes pause ambient). *checker* and *busy* may be set later
    (:attr:`checker`, :attr:`busy`).
    """

    def __init__(
        self,
        settings: AmbientSettings,
        session: Any,
        *,
        base_dir: Optional[Path] = None,
        vad: Optional[VadFn] = None,
        checker: Optional[Checker] = None,
        busy: Optional[Callable[[], bool]] = None,
        source: Optional[str] = None,
        notify: Optional[Callable[[], None]] = None,
        rate: int = RATE,
        file_format: str = "flac",
        chunk_s: Optional[float] = None,
    ) -> None:
        self.s = settings
        # Same audio as a manual take: recording.rate / file_extension / chunk_size.
        self.rate = int(rate) or RATE
        self.frame = max(1, int(round(self.rate * FRAME_S)))  # 40 ms at the capture rate
        fmt = str(file_format or "flac").lower().lstrip(".")
        if fmt not in SOUNDFILE_FORMATS:
            logger.warning(f"ambient: unsupported file format {fmt!r}, writing flac")
            fmt = "flac"
        self.file_format = fmt
        self.chunk_s = float(settings.chunk_s or chunk_s or 120.0)
        self.session = session
        out = Path(settings.output_dir).expanduser()
        if not out.is_absolute() and base_dir is not None:
            out = Path(base_dir) / out
        self.output_dir = out
        self.checker = checker
        self.busy = busy
        self.source = source or settings.source or "@DEFAULT_SOURCE@"
        self._vad = vad
        self._notify_cb = notify
        self.seg = Segmenter(settings, self.rate)
        self._lock = threading.RLock()
        self.candidates: Dict[str, Candidate] = {}
        self.current: Optional[Candidate] = None
        self._buf: List[np.ndarray] = []
        self._buf_s = 0.0
        self._check_audio: List[np.ndarray] = []
        self._check_audio_s = 0.0
        self._chunk_index = 0
        self.enabled = False
        self.paused_reason: Optional[str] = None
        self.error: Optional[str] = None
        self._proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._restart = threading.Event()  # set_source(): reopen parec on the new source
        # Input meter for the HUD's ambient window: off unless a viewer asks (set_meter).
        self.meter = False
        self.level_trace = LevelTrace()
        self.level_db = 0.0  # last bin's peak on the recorder's 0..120 scale (dBFS + 120)
        self._meter_buf: List[np.ndarray] = []
        self._meter_n = 0
        self._last_purge = 0.0
        self._sending: Dict[str, threading.Event] = {}  # candidate id -> "try again now"
        self._shutdown = threading.Event()  # the process or the recorder is going away
        self._load()

    # ------------------------------------------------------------------ lifecycle

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            self.enabled = True
            return
        self.enabled = True
        self.error = None
        self._stop.clear()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._thread = threading.Thread(target=self._run, name="pawn-ambient", daemon=True)
        self._thread.start()
        self._notify()

    def stop(self) -> None:
        self.enabled = False
        self._stop.set()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=10)
        self._thread = None
        with self._lock:
            self._handle(self.seg.close("disabled"))
        self._notify()

    def shutdown(self) -> None:
        """:meth:`stop`, and stop retrying uploads. What is not sent stays
        ``promoted`` on disk; :meth:`resume_pending` sends it at the next start."""
        self.stop()
        self._shutdown.set()
        with self._lock:
            for wake in self._sending.values():
                wake.set()

    def resume_pending(self) -> None:
        """Send the kept conversations an earlier run could not deliver."""
        with self._lock:
            waiting = [c for c in self.candidates.values() if c.closed and c.chunks and (
                c.state == PROMOTED or (c.state == FAILED and c.label))]
        for cand in waiting:
            logger.info(f"ambient: resuming upload of {cand.label or cand.id}")
            self._finalize_async(cand)

    # ------------------------------------------------------------------ public state

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            cur = self.current.public() if self.current is not None else None
            recent = sorted(self.candidates.values(), key=lambda c: c.started_at, reverse=True)
            return {
                "enabled": self.enabled,
                "source": self.source,
                "meter": self.meter,
                "paused": self.paused_reason,
                "error": self.error,
                "checker": self.checker is not None,
                "current": cur,
                "candidates": [c.public() for c in recent[:20]],
            }

    def set_meter(self, on: bool) -> None:
        """Compute the input waveform for the HUD (cheap, but only while someone looks)."""
        self.meter = bool(on)
        if not self.meter:
            self._meter_buf, self._meter_n = [], 0
        self._notify()

    def _meter_frame(self, frame: np.ndarray) -> None:
        """Fold 40 ms frames into WAVE_BINS_PER_SEC peak bins on :attr:`level_trace`."""
        self._meter_buf.append(frame)
        self._meter_n += len(frame)
        per_bin = self.rate // WAVE_BINS_PER_SEC
        if self._meter_n < per_bin:
            return
        audio = np.concatenate(self._meter_buf)
        full = (len(audio) // per_bin) * per_bin
        mags = np.abs(audio[:full].astype(np.int32)).reshape(-1, per_bin).max(axis=1)
        peaks = [round(float(m) / 32768.0, 3) for m in mags]
        rest = audio[full:]
        self._meter_buf, self._meter_n = ([rest], len(rest)) if len(rest) else ([], 0)
        self.level_trace.push(peaks)
        top = max(peaks[-1], 1e-6)
        self.level_db = max(0.0, 20.0 * float(np.log10(top)) + 120.0)

    def get(self, cid: str) -> Optional[Candidate]:
        with self._lock:
            return self.candidates.get(cid)

    # ------------------------------------------------------------------ user actions

    def rename(self, cid: str, label: str) -> Candidate:
        with self._lock:
            cand = self._require(cid)
            if cand.state == PUBLISHED:
                raise ValueError("already published")
            new = clean_label(label)
            if not new:
                raise ValueError("label is empty")
            cand.label = new
            self._save(cand)
        self._notify()
        return cand

    def discard(self, cid: str) -> Candidate:
        """Drop a candidate (open or closed) and delete its local audio."""
        with self._lock:
            cand = self._require(cid)
            if cand.state == PUBLISHED:
                raise ValueError("already published")
            cand.state = DISCARDED
            for path in cand.chunks:
                Path(path).unlink(missing_ok=True)
            cand.chunks = []
            if cand is self.current:
                self._check_audio, self._check_audio_s = [], 0.0
                self._buf, self._buf_s = [], 0.0
            self._save(cand)
        self._notify()
        return cand

    def promote(self, cid: str, label: Optional[str] = None) -> Candidate:
        """Keep a candidate as a session. A closed one is uploaded now."""
        with self._lock:
            cand = self._require(cid)
            if cand.state == PUBLISHED:
                raise ValueError("already published")
            if cand.state == DISCARDED and not cand.chunks:
                raise ValueError("discarded: audio is gone")
            if label:
                cand.label = clean_label(label)
            if not cand.label:
                cand.label = proposed_label(self.s.name_prefix, _parse_iso(cand.started_at), "")
            cand.state = PROMOTED
            cand.error = None
            self._save(cand)
            closed = cand.closed
        if closed:
            self._finalize_async(cand)
        self._notify()
        return cand

    def cut(self, label: Optional[str] = None, reason: str = "cut") -> Optional[Candidate]:
        """Close the open conversation now, keep it and upload it.

        Listening resumes from scratch: the next conversation opens on speech and
        goes through the coherence check as usual. Returns None when nothing is open.
        """
        with self._lock:
            cand = self.current
            if cand is None:
                return None
            if cand.state != DISCARDED:
                if label:
                    cand.label = clean_label(label)
                if not cand.label:
                    cand.label = proposed_label(self.s.name_prefix, _parse_iso(cand.started_at), cand.title)
                cand.state = PROMOTED
                cand.error = None
            events = self.seg.close(reason)
            if events:
                self._handle(events)
            else:  # segmenter already idle: close the candidate directly
                self._close(reason)
            self.seg.reset()
        self._notify()
        return cand

    def set_source(self, source: str) -> None:
        """Listen on another PulseAudio source. The open conversation is cut and kept."""
        source = (source or "").strip()
        if not source or source == self.source:
            return
        self.cut(reason="source")
        with self._lock:
            self.source = source
            self.error = None
        thread = self._thread
        if thread is not None and thread.is_alive():
            self._restart.set()
            proc = self._proc
            if proc is not None and proc.poll() is None:
                proc.terminate()
        logger.info(f"ambient: source → {source}")
        self._notify()

    # ------------------------------------------------------------------ audio loop

    def _run(self) -> None:
        vad = self._vad or default_vad()
        self._vad = vad
        delay = 1.0
        while not self._stop.is_set():
            try:
                restarting = self._read_loop(vad)
                delay = 1.0
                if restarting:
                    continue  # set_source(): reopen at once on the new device
            except FileNotFoundError:
                self.error = "parec not found — install pulseaudio-utils"
                logger.error(f"ambient: {self.error}")
                self.enabled = False
                self._notify()
                return
            except Exception as exc:  # noqa: BLE001
                self.error = str(exc)
                logger.warning(f"ambient: capture failed: {exc}")
                self._notify()
            if self._stop.wait(delay):
                break
            delay = min(30.0, delay * 2)

    def _read_loop(self, vad: VadFn) -> bool:
        """Read frames until parec ends. True when it was stopped to switch source."""
        self._restart.clear()
        cmd = [
            "parec", f"--device={self.source}", "--format=s16le",
            f"--rate={self.rate}", "--channels=1", "--latency-msec=80",
        ]
        self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        stdout = self._proc.stdout
        assert stdout is not None
        nbytes = self.frame * 2
        if self.error:
            self.error = None
            self._notify()
        logger.info(f"ambient: listening on {self.source}")
        try:
            while not self._stop.is_set():
                data = self._read_frame(nbytes)
                if not data or len(data) < nbytes:
                    if self._stop.is_set():
                        return False
                    if self._restart.is_set():
                        return True
                    raise RuntimeError(f"parec ended on {self.source}")
                frame = np.frombuffer(data, dtype=np.int16).copy()
                if self.meter:
                    self._meter_frame(frame)
                self.process_frame(frame, vad)
                self._maybe_purge()
        finally:
            if self._proc is not None and self._proc.poll() is None:
                self._proc.terminate()
            self._proc = None

    def _read_frame(self, nbytes: int) -> bytes:
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        try:
            proc.stdout.fileno()
        except OSError:  # not a real pipe
            return proc.stdout.read(nbytes)
        return read_exact(proc, nbytes, STALL_S)

    def process_frame(self, frame: np.ndarray, vad: Optional[VadFn] = None) -> None:
        """One 40 ms int16 frame at :attr:`rate` (public for tests)."""
        pause = self._pause_reason()
        with self._lock:
            if pause != self.paused_reason:
                self.paused_reason = pause
                # A manual take owns the audio: close what we have. A PAWN voice
                # turn only drops its frames, so asking PAWN something mid-meeting
                # does not split the conversation.
                if pause == "manual":
                    self._handle(self.seg.close(pause))
                    self.seg.reset()
                self._notify()
            if pause is not None:
                return
            fn = vad or self._vad
            prob = fn(to_vad_rate(frame, self.rate)) if fn is not None else 0.0
            self._handle(self.seg.feed(frame, prob >= self.s.vad_threshold))

    def _pause_reason(self) -> Optional[str]:
        if bool(getattr(self.session, "is_recording", False)):
            return "manual"
        busy = self.busy
        if busy is not None:
            try:
                if busy():
                    return "assistant"
            except Exception:  # noqa: BLE001
                pass
        return None

    # ------------------------------------------------------------------ segment events

    def _handle(self, events: List[SegEvent]) -> None:
        for ev in events:
            if ev.kind == "open":
                self._open()
            elif ev.kind == "audio" and ev.audio is not None:
                self._audio(ev.audio)
            elif ev.kind == "check":
                self._check_async(self.current, final=False)
            elif ev.kind == "close":
                self._close(ev.reason)

    def _open(self) -> None:
        now = datetime.datetime.now().astimezone()
        cid = now.strftime("%y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:4]
        cand = Candidate(id=cid, started_at=now.replace(microsecond=0).isoformat())
        self.current = cand
        self.candidates[cid] = cand
        self._buf, self._buf_s = [], 0.0
        self._check_audio, self._check_audio_s = [], 0.0
        self._chunk_index = 0
        self._save(cand)
        logger.info(f"ambient: candidate {cid} opened")
        self._notify()

    def _audio(self, audio: np.ndarray) -> None:
        cand = self.current
        if cand is None or cand.state == DISCARDED:
            return
        secs = len(audio) / self.rate
        cand.duration_s = round(self.seg.duration_s, 1)
        cand.speech_s = round(self.seg.speech_s, 1)
        if self._check_audio_s < self.s.check_max_audio_s:
            self._check_audio.append(audio)
            self._check_audio_s += secs
        self._buf.append(audio)
        self._buf_s += secs
        if self._buf_s >= self.chunk_s:
            self._flush_chunk(cand)

    def _flush_chunk(self, cand: Candidate) -> None:
        if not self._buf:
            return
        import soundfile as sf

        audio = np.concatenate(self._buf)
        self._buf, self._buf_s = [], 0.0
        self._chunk_index += 1
        path = self.output_dir / f"{cand.id}_{self._chunk_index:02}.{self.file_format}"
        data = audio.astype(np.float32) / 32768.0
        gain = float(getattr(self.session, "gain", 1.0) or 1.0)
        if gain != 1.0:  # same as a manual take (session gain, clipped)
            data = np.clip(data * gain, -1.0, 32767 / 32768.0)
        try:
            fmt = SOUNDFILE_FORMATS[self.file_format]
            subtype = None if fmt in ("OGG", "MP3") else "PCM_16"
            sf.write(str(path), data, self.rate, format=fmt, subtype=subtype)
            cand.chunks.append(str(path))
            self._save(cand)
        except Exception as exc:  # noqa: BLE001
            logger.error(f"ambient: writing {path} failed: {exc}")
            cand.error = str(exc)

    def _close(self, reason: str) -> None:
        cand = self.current
        if cand is None:
            return
        self.current = None
        cand.duration_s = round(self.seg.duration_s, 1)
        cand.speech_s = round(self.seg.speech_s, 1)
        if cand.state != DISCARDED:
            self._flush_chunk(cand)
        cand.closed_at = datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()
        cand.close_reason = reason
        logger.info(f"ambient: candidate {cand.id} closed ({reason}, {cand.speech_s:.0f}s speech, {cand.state})")
        if cand.state == PROMOTED:
            self._save(cand)
            self._finalize_async(cand)
        elif cand.state == LISTENING:
            if cand.speech_s < self.s.min_close_speech_s:
                cand.state = REJECTED
                cand.reason = "too short"
                self._save(cand)
            else:
                self._check_async(cand, final=True)
        elif cand.state == UNDECIDED and cand.checks < 2:
            self._check_async(cand, final=True)
        else:
            self._save(cand)  # CHECKING: the running check finalizes it; REJECTED / DISCARDED: kept
        self._check_audio, self._check_audio_s = [], 0.0
        self._notify()

    # ------------------------------------------------------------------ coherence check

    def _check_async(self, cand: Optional[Candidate], *, final: bool) -> None:
        if cand is None or cand.state == DISCARDED:
            return
        if self.checker is None:
            cand.state = UNDECIDED
            cand.reason = "no checker"
            self._save(cand)
            self._notify()
            return
        audio = np.concatenate(self._check_audio) if self._check_audio else None
        if audio is None:
            audio = _read_chunks(cand.chunks, self.s.check_max_audio_s, self.rate)
        if audio is None or not audio.size:
            cand.state = REJECTED
            cand.reason = "no audio"
            self._save(cand)
            return
        cand.state = CHECKING
        cand.checks += 1
        self._save(cand)
        self._notify()
        threading.Thread(
            target=self._run_check, args=(cand, audio), name="pawn-ambient-check", daemon=True
        ).start()

    def _run_check(self, cand: Candidate, audio: np.ndarray) -> None:
        checker = self.checker
        try:
            audio16 = to_vad_rate(audio, self.rate)
            result = checker(audio16.astype(np.float32) / 32768.0, RATE) if checker else {}
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"ambient: check failed for {cand.id}: {exc}")
            result = {"coherent": None, "reason": f"check failed: {exc}"}
        finalize = False
        with self._lock:
            if cand.state == DISCARDED:
                return
            if cand.state != CHECKING:  # promoted / rejected by hand meanwhile
                return
            coherent = result.get("coherent")
            cand.title = str(result.get("title") or cand.title or "")
            cand.reason = str(result.get("reason") or "")
            cand.language = str(result.get("language") or "")
            if coherent is True:
                cand.state = PROMOTED
                if not cand.label:
                    started = _parse_iso(cand.started_at)
                    cand.label = proposed_label(self.s.name_prefix, started, str(result.get("slug") or cand.title))
                finalize = cand.closed
            elif coherent is False:
                cand.state = REJECTED
            else:
                cand.state = UNDECIDED
            self._save(cand)
        logger.info(f"ambient: candidate {cand.id} → {cand.state} ({cand.label or cand.reason})")
        if finalize:
            self._finalize_async(cand)
        self._notify()

    # ------------------------------------------------------------------ upload + publish

    def _finalize_async(self, cand: Candidate) -> None:
        with self._lock:
            wake = self._sending.get(cand.id)
            if wake is not None:
                wake.set()  # already on it: try again now
                return
            self._sending[cand.id] = threading.Event()
        threading.Thread(target=self._send, args=(cand,), name="pawn-ambient-publish", daemon=True).start()

    def _send(self, cand: Candidate) -> None:
        """:meth:`finalize` until it works, the candidate is dropped, or we shut down."""
        failures = 0
        try:
            while not self._shutdown.is_set():
                wake = self._sending[cand.id]
                wake.clear()
                if self.finalize(cand) or not cand.chunks:
                    return
                delay = RETRY_S[min(failures, len(RETRY_S) - 1)]
                failures += 1
                wake.wait(delay)
                if self._shutdown.is_set() or cand.state not in (PROMOTED, FAILED) or cand.id not in self.candidates:
                    return
        finally:
            with self._lock:
                self._sending.pop(cand.id, None)

    def finalize(self, cand: Candidate) -> bool:
        """Upload a closed, promoted candidate and publish its diarize job.

        True once the queue has the job. The upload uses fixed keys, so running
        it again after a failure is safe."""
        uploader = getattr(self.session, "_uploader", None)
        producer = getattr(self.session, "queue_producer", None)
        label = cand.label or cand.id
        try:
            if not cand.chunks:
                raise RuntimeError("no audio chunks")
            if uploader is None or producer is None:
                raise RuntimeError("S3 upload / queue not configured")
            keys = []
            for path in cand.chunks:
                keys.append(uploader.upload_file(local_path=path, session_id=label, conversation_id=None))
            bucket = getattr(uploader, "bucket", "")
            uris = [f"s3://{bucket}/{k}" if bucket else k for k in keys]
            td = (getattr(self.session, "queue_job_config", None) or {}).get("transcribe_diarize") or {}
            # Same job as a manual take's closing message: every transcribe_diarize
            # key, and session_completed so the server resolves speakers (it skips
            # item extraction for kind: ambient).
            payload = build_transcribe_diarize_payload(
                session=label, audio_paths=uris, transcribe_config=td,
                chain_agent=CHAIN_AGENT_SESSION_COMPLETED, kind=KIND,
            )
            producer.publish(payload)
            with self._lock:
                cand.s3_keys = keys
                cand.state = PUBLISHED
                cand.error = None
                self._save(cand)
            self._log_session(cand, keys)
            logger.info(f"ambient: published {label} ({len(keys)} chunks)")
            self._notify()
            return True
        except Exception as exc:  # noqa: BLE001
            logger.error(f"ambient: publishing {label} failed: {exc}")
            with self._lock:
                if cand.state != DISCARDED and not self._shutdown.is_set():
                    cand.state = FAILED
                    cand.error = str(exc)
                    self._save(cand)
        self._notify()
        return False

    def _log_session(self, cand: Candidate, keys: List[str]) -> None:
        """Mirror the published session into ``recordings.jsonl`` so it shows in the catalog."""
        rec = getattr(self.session, "recording_logger", None)
        if rec is None:
            return
        try:
            started = _parse_iso(cand.started_at)
            rec.write_session_start(
                session_id=cand.id, conversation_id=None, device_id=None, device_name=self.source,
                sample_rate=self.rate, channels=1, format=self.file_format, started_at=started,
                session_label=cand.label, kind=KIND,
            )
            for i, (path, key) in enumerate(zip(cand.chunks, keys), start=1):
                rec.write_chunk(
                    session_id=cand.id, chunk_index=i, file_path=path, started_at=None,
                    duration_sec=_duration(path), s3_object_key=key, s3_uploaded=True,
                )
            rec.write_session_end(
                session_id=cand.id, ended_at=_parse_iso(cand.closed_at) if cand.closed_at else None,
                total_duration_sec=cand.duration_s, chunk_count=len(cand.chunks),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"ambient: catalog log failed: {exc}")

    # ------------------------------------------------------------------ persistence

    def _sidecar(self, cid: str) -> Path:
        return self.output_dir / f"{cid}.json"

    def _save(self, cand: Candidate) -> None:
        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            tmp = self._sidecar(cand.id).with_suffix(".json.tmp")
            tmp.write_text(json.dumps(asdict(cand), ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self._sidecar(cand.id))
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"ambient: saving {cand.id} failed: {exc}")

    def _load(self) -> None:
        if not self.output_dir.is_dir():
            return
        fields = set(Candidate.__dataclass_fields__)
        for path in sorted(self.output_dir.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                cand = Candidate(**{k: v for k, v in raw.items() if k in fields})
            except Exception:  # noqa: BLE001
                continue
            if not cand.closed:  # the process died mid-candidate
                cand.closed_at = cand.started_at
                cand.close_reason = "interrupted"
                if cand.state in (LISTENING, CHECKING):
                    cand.state = UNDECIDED
                    cand.reason = "interrupted"
                self._save(cand)
            elif cand.state == CHECKING:
                cand.state = UNDECIDED
                self._save(cand)
            self.candidates[cand.id] = cand

    def purge(self, now: Optional[datetime.datetime] = None) -> List[str]:
        """Delete kept (rejected / undecided / discarded / failed) candidates past retention."""
        now = now or datetime.datetime.now().astimezone()
        cutoff = now - datetime.timedelta(days=self.s.retention_days)
        removed: List[str] = []
        with self._lock:
            for cid, cand in list(self.candidates.items()):
                if cand.state not in KEEP_STATES or not cand.closed or cand is self.current:
                    continue
                if _parse_iso(cand.closed_at) > cutoff:
                    continue
                for path in cand.chunks:
                    Path(path).unlink(missing_ok=True)
                self._sidecar(cid).unlink(missing_ok=True)
                del self.candidates[cid]
                removed.append(cid)
        if removed:
            logger.info(f"ambient: purged {len(removed)} old candidates")
            self._notify()
        return removed

    def _maybe_purge(self) -> None:
        now = time.monotonic()
        if now - self._last_purge < 3600:
            return
        self._last_purge = now
        threading.Thread(target=self.purge, name="pawn-ambient-purge", daemon=True).start()

    # ------------------------------------------------------------------ helpers

    def _require(self, cid: str) -> Candidate:
        cand = self.candidates.get(cid)
        if cand is None:
            raise KeyError(cid)
        return cand

    def _notify(self) -> None:
        cb = self._notify_cb
        if cb is None:
            return
        try:
            cb()
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"ambient notify failed: {exc}")


def _parse_iso(value: Optional[str]) -> datetime.datetime:
    try:
        moment = datetime.datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        moment = datetime.datetime.now()
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment


def _duration(path: str) -> float:
    try:
        import soundfile as sf

        return float(sf.info(path).duration)
    except Exception:  # noqa: BLE001
        return 0.0


def to_vad_rate(audio: np.ndarray, rate: int) -> np.ndarray:
    """int16 *audio* at *rate* resampled to :data:`RATE` (unchanged when equal)."""
    if rate == RATE or not audio.size:
        return audio
    try:
        from math import gcd

        from scipy.signal import resample_poly

        g = gcd(RATE, rate)
        out = resample_poly(audio.astype(np.float32), RATE // g, rate // g)
    except ImportError:
        n = max(1, int(round(len(audio) * RATE / rate)))
        out = np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio.astype(np.float32))
    return np.clip(np.round(out), -32768, 32767).astype(np.int16)


def _read_chunks(paths: List[str], max_s: float, rate: int = RATE) -> Optional[np.ndarray]:
    import soundfile as sf

    out: List[np.ndarray] = []
    total = 0
    for path in paths:
        try:
            data, _ = sf.read(path, dtype="int16")
        except Exception:  # noqa: BLE001
            continue
        out.append(np.asarray(data).reshape(-1))
        total += len(out[-1])
        if total >= max_s * rate:
            break
    if not out:
        return None
    return np.concatenate(out)[: int(max_s * rate)]


__all__ = [
    "AmbientMonitor", "AmbientSettings", "Candidate", "KIND", "Segmenter", "clean_label",
    "default_vad", "proposed_label", "slugify", "to_vad_rate",
]
