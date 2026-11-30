"""Remote-first TTS (Kokoro on pawn-server → Piper) and command ASR (edge whisper → faster-whisper)."""

from __future__ import annotations

import io
import logging
import time
import wave
from typing import Any

import numpy as np

from pawn_assistant.backends.chain import Chain, NoBackend, RemoteGate
from pawn_assistant.backends.edge_client import SPEECH_SAMPLE_RATE, EdgeError
from pawn_assistant.pipeline.asr import TranscriptResult, clean_transcript

logger = logging.getLogger(__name__)


class _Local:
    """Chain adapter for an in-process engine (``PiperTTS`` / ``WhisperASR``)."""

    id = "local"
    gate = None

    def __init__(self, engine: Any) -> None:
        self.engine = engine

    def unavailable(self) -> str | None:
        return None


class _FallbackBase:
    part = ""

    def __init__(self, backends: list[Any], name: str) -> None:
        self.chain = Chain(backends, name=name)
        self.local = next((b.engine for b in backends if isinstance(b, _Local)), None)
        self.remote = next((b for b in backends if not isinstance(b, _Local)), None)

    @property
    def remote_leads(self) -> bool:
        return self.remote is not None and self.chain.first() is self.remote

    @property
    def local_resident(self) -> bool:
        return bool(self.local is not None and self.local.resident)

    @property
    def resident(self) -> bool:
        return self.remote_leads or self.local_resident

    def remote_parts(self) -> list[str]:
        return [self.part] if self.remote_leads else []

    def load(self) -> None:
        """Prefetch: only loads the local engine when it would answer."""
        if self.remote_leads or self.local is None:
            return
        if self.chain.first() is not None:
            self.local.load()

    def unload(self) -> None:
        if self.local is not None:
            self.local.unload()

    def describe(self) -> dict[str, Any]:
        out = self.chain.describe()
        out["local_resident"] = self.local_resident
        return out

    def _run(self, op):
        try:
            return self.chain.run(op)
        except NoBackend as exc:
            raise RuntimeError(str(exc)) from exc


# ---------------------------------------------------------------------------- TTS


class RemoteTTS:
    id = "remote"

    def __init__(self, gate: RemoteGate, *, voice: str = "", speed: float = 1.0, language: str = "") -> None:
        self.gate = gate
        self.voice = voice
        self.speed = speed
        self.language = language

    def unavailable(self) -> str | None:
        return self.gate.unavailable()

    def synthesize(self, text: str):
        from pawn_assistant.audio.tts import Speech

        t0 = time.perf_counter()
        pcm = self.gate.client.speech(text, voice=self.voice, speed=self.speed, language=self.language)
        if len(pcm) % 2:
            pcm = pcm[:-1]
        return Speech(pcm, SPEECH_SAMPLE_RATE, (time.perf_counter() - t0) * 1000.0)


class FallbackTTS(_FallbackBase):
    """``PiperTTS`` surface; falls back per sentence (the loop synthesizes each one)."""

    part = "tts"

    def __init__(self, backends: list[Any]) -> None:
        super().__init__(backends, name="tts")

    def synthesize(self, text: str):
        return self._run(lambda b: b.synthesize(text) if b.gate is not None else b.engine.synthesize(text))

    def speak(self, text: str):
        from pawn_assistant.audio.beep import play_pcm

        speech = self.synthesize(text)
        if speech.pcm:
            play_pcm(speech.pcm, speech.sample_rate, block=True)
        return speech


# ---------------------------------------------------------------------------- ASR


def wav_bytes(audio: np.ndarray, sample_rate: int) -> bytes:
    pcm = (np.clip(np.asarray(audio, dtype=np.float32).reshape(-1), -1.0, 1.0) * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sample_rate))
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


class RemoteASR:
    id = "remote"

    def __init__(self, gate: RemoteGate, *, model: str = "", language: str | None = None, initial_prompt: str = "") -> None:
        self.gate = gate
        self.model = model
        self.language = language or ""
        self.initial_prompt = initial_prompt.strip()
        self.last_model: str | None = None

    def unavailable(self) -> str | None:
        return self.gate.unavailable()

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16_000) -> TranscriptResult:
        duration_ms = 1000.0 * len(np.asarray(audio).reshape(-1)) / float(sample_rate)
        t0 = time.perf_counter()
        out = self.gate.client.asr(
            wav_bytes(audio, sample_rate),
            language=self.language,
            prompt=self.initial_prompt,
            model=self.model,
        )
        self.last_model = out.get("model")
        text = clean_transcript(str(out.get("text") or ""), self.initial_prompt)
        return TranscriptResult(text=text, duration_ms=duration_ms, infer_ms=(time.perf_counter() - t0) * 1000.0)


class FallbackASR(_FallbackBase):
    """``WhisperASR`` surface."""

    part = "asr"

    def __init__(self, backends: list[Any]) -> None:
        super().__init__(backends, name="asr")

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16_000) -> TranscriptResult:
        return self._run(
            lambda b: b.transcribe(audio, sample_rate) if b.gate is not None else b.engine.transcribe(audio, sample_rate)
        )


__all__ = ["EdgeError", "FallbackASR", "FallbackTTS", "RemoteASR", "RemoteTTS", "wav_bytes"]
