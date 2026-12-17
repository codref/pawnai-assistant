"""Replay a recorded utterance through the real endpointing (``pawn-assistant replay``).

Feeds a WAV frame by frame into a ``WakeLoop`` with the real Silero VAD and
level tracker — no mic, no ASR, no commands — and reports where each listen
ended and why. Built from debug captures (``debug-audio/*_utt.wav``,
``*_park.wav``): the next "it cut me off" is checked in seconds, not guessed.

Captures already lost their first ``head_trim_ms`` (the wake beep), so the
replay arms at once (``post_wake_arm_ms = 0``). Pass the matching
``*_wake_*.wav`` as ``wake_audio`` to learn the voice level the way a real
wake word does.
"""

from __future__ import annotations

import dataclasses
import threading
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from pawn_assistant.commands.base import CommandContext
from pawn_assistant.config import Settings
from pawn_assistant.pipeline.level import LevelTracker
from pawn_assistant.pipeline.loop import State, WakeLoop
from pawn_assistant.pipeline.vad import SileroVAD


@dataclass
class ReplayEnd:
    """One listen that ended: ``at_s`` into the audio, and why."""

    at_s: float
    end: str  # silence | cap | window | timeout | no_speech
    info: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:
        extra = ", ".join(f"{k}={v}" for k, v in self.info.items() if k != "end")
        return f"{self.at_s:6.2f}s  {self.end:<9} {extra}"


def read_wav(path: Path | str, sample_rate: int = 16_000) -> np.ndarray:
    """Mono float32 at ``sample_rate`` (debug captures already are)."""
    with wave.open(str(path)) as w:
        rate, channels = w.getframerate(), w.getnchannels()
        raw = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    audio = raw.astype(np.float32) / 32768.0
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1)
    if rate != sample_rate:
        from pawn_assistant.audio.capture import resample_mono

        audio = resample_mono(audio, rate, sample_rate)
    return audio


class _Capture:
    overruns = 0

    class device_info:
        name = "replay"
        stream_rate = 16_000

    def start_utt_record(self) -> None:
        pass

    def stop_utt_record(self) -> tuple[np.ndarray, int]:
        return np.zeros(0, np.float32), 16_000

    def cut_utt_record(self) -> tuple[np.ndarray, int]:
        return np.zeros(0, np.float32), 16_000

    def drain(self) -> None:
        pass


class _Wake:
    def reset(self) -> None:
        pass


class _Holder:
    """A floor holder that does not park: the conversation's long-turn rules."""

    name = "replay"

    def parking(self, ctx: Any) -> bool:
        return False


class _Router:
    def __init__(self, floor: bool) -> None:
        self.owner = _Holder() if floor else None

    def floor_owner(self) -> Any:
        return self.owner

    def awaiting_answer(self) -> bool:
        return False

    def drop_question(self) -> None:
        pass


def replay(
    audio: np.ndarray,
    *,
    wake_audio: np.ndarray | None = None,
    floor: bool = False,
    followup: bool = False,
    listen_ms: float = 8000.0,
    settings: Settings | None = None,
    level: LevelTracker | None = None,
    vad: Any | None = None,
    continue_after_end: bool = True,
) -> list[ReplayEnd]:
    """Run ``audio`` through the endpointing; one :class:`ReplayEnd` per closed listen.

    ``floor``: a conversation holds the floor (long-turn pause and cap).
    ``followup``: the listen is a follow-up window of ``listen_ms`` (no wake word).
    After an end the replay re-opens a follow-up listen on the rest of the audio,
    so a cut mid-sentence shows as two ends.
    """
    base = settings or Settings()
    cfg = dataclasses.replace(base, post_wake_arm_ms=0, head_trim_ms=0)
    loop = WakeLoop.__new__(WakeLoop)
    loop.settings = cfg
    loop.capture = _Capture()
    loop.vad = vad if vad is not None else SileroVAD(threshold=cfg.vad_threshold)
    loop.level = level or LevelTracker(
        max_gain_db=float(cfg.vad_normalize_max_gain_db), enabled=bool(cfg.vad_normalize)
    )
    loop.wake = _Wake()
    loop.stream_asr = None
    loop._streaming = False
    loop.debug = None
    loop.harvest = None
    loop.journal = None
    loop._emit_event = lambda _ev: None
    loop._lock = threading.Lock()
    loop._stop = threading.Event()
    loop._barge = threading.Event()
    loop._state = State.IDLE
    loop._state_since = 0.0
    loop._asr_thread = None
    loop.ctx = CommandContext()
    loop.ctx.floor_listen_ms = listen_ms
    loop.router = _Router(floor)
    loop._set_state = lambda state: setattr(loop, "_state", state)

    frame_n = int(cfg.frame_samples)
    frame_ms = 1000.0 * frame_n / cfg.sample_rate
    if wake_audio is not None:
        for i in range(0, wake_audio.size - frame_n + 1, frame_n):
            loop.level.observe_idle(wake_audio[i : i + frame_n])
        loop.level.on_wake()

    ends: list[ReplayEnd] = []
    pos = {"i": 0}
    stopped = {"v": False}

    def _at() -> float:
        return round(pos["i"] * frame_ms / 1000.0, 2)

    def _open(as_followup: bool) -> None:
        loop._reset_turn(debounce_ms=0)
        loop._followup = as_followup
        loop._listen_wait_ms = max(1000.0, listen_ms if as_followup else float(cfg.speech_wait_ms))
        loop._state = State.AWAKE

    def _closed(end: str, info: dict[str, Any] | None = None) -> None:
        ends.append(ReplayEnd(_at(), end, dict(info or {})))
        if continue_after_end:
            _open(True)
        else:
            stopped["v"] = True

    loop._begin_transcribe = lambda: _closed(
        (loop._end_info or {}).get("end", "silence"), loop._end_info
    )
    loop._overflow_chunk = lambda *, final: _closed("cap", loop._end_info)
    loop._park_chunk = lambda sink=None: _closed("park", loop._end_info)

    def _timeout() -> None:
        ends.append(ReplayEnd(_at(), "timeout"))
        stopped["v"] = True

    def _idle(**_kw: Any) -> None:
        ends.append(ReplayEnd(_at(), "no_speech"))
        stopped["v"] = True

    loop._on_followup_timeout = _timeout
    loop._return_to_idle = _idle
    loop._harvest_resolve = lambda *a, **k: None

    _open(followup)
    for i in range(0, audio.size - frame_n + 1, frame_n):
        pos["i"] = i // frame_n + 1
        loop._handle_frame(audio[i : i + frame_n], frame_ms)
        if stopped["v"]:
            break
    return ends


def pad_with_room(audio: np.ndarray, seconds: float, sample_rate: int = 16_000) -> np.ndarray:
    """Append ``seconds`` of the recording's own quietest stretch (room tone)."""
    win = int(0.5 * sample_rate)
    if audio.size < win:
        return np.concatenate([audio, np.zeros(int(seconds * sample_rate), np.float32)])
    rms = [float(np.sqrt(np.mean(audio[i : i + win] ** 2))) for i in range(0, audio.size - win + 1, win)]
    quiet = int(np.argmin(rms)) * win
    tone = audio[quiet : quiet + win]
    reps = int(np.ceil(seconds * sample_rate / win))
    return np.concatenate([audio, np.tile(tone, reps)[: int(seconds * sample_rate)]])
