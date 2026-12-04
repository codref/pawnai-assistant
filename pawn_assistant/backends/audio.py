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

    def __init__(
        self,
        gate: RemoteGate,
        *,
        voice: str = "",
        speed: float = 1.0,
        language: str = "",
        voice_for: Any = None,
    ) -> None:
        self.gate = gate
        self.voice = voice
        self.speed = speed
        self.language = language
        # lang → Kokoro voice id ("" = the server's default for that language).
        self.voice_for = voice_for

    def unavailable(self) -> str | None:
        return self.gate.unavailable()

    def synthesize(self, text: str, lang: str | None = None):
        from pawn_assistant.audio.tts import Speech

        voice = self.voice
        if lang and self.voice_for is not None:
            voice = self.voice_for(lang) or ("" if lang != self.language else self.voice)
        t0 = time.perf_counter()
        pcm = self.gate.client.speech(text, voice=voice, speed=self.speed, language=lang or self.language)
        if len(pcm) % 2:
            pcm = pcm[:-1]
        return Speech(pcm, SPEECH_SAMPLE_RATE, (time.perf_counter() - t0) * 1000.0)


class FallbackTTS(_FallbackBase):
    """``PiperTTS`` surface; falls back per sentence (the loop synthesizes each one)."""

    part = "tts"

    def __init__(self, backends: list[Any]) -> None:
        super().__init__(backends, name="tts")

    def synthesize(self, text: str, lang: str | None = None):
        def _op(b):
            if b.gate is not None:
                return b.synthesize(text, lang)
            return b.engine.synthesize(text, lang) if lang else b.engine.synthesize(text)

        return self._run(_op)

    def speak(self, text: str, lang: str | None = None):
        from pawn_assistant.audio.beep import play_pcm

        speech = self.synthesize(text, lang)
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

    def __init__(
        self,
        gate: RemoteGate,
        *,
        model: str = "",
        language: str | None = None,
        initial_prompt: str = "",
        tracker: Any = None,
        prompts: Any = None,
    ) -> None:
        self.gate = gate
        self.model = model
        self.language = language or ""
        self.initial_prompt = initial_prompt.strip()
        # Multilingual (see ``WhisperASR``): forced language or the allowed set.
        self.tracker = tracker
        self.prompts = prompts
        self.last_model: str | None = None

    def unavailable(self) -> str | None:
        return self.gate.unavailable()

    def _request(self) -> tuple[str, tuple[str, ...], str, dict[str, str]]:
        """(language, candidates, prompt, per-language prompts) for this decode."""
        if self.tracker is None:
            return self.language, (), self.initial_prompt, {}
        forced, candidates = self.tracker.asr_plan()
        prompt_of = self.prompts or (lambda _lang: self.initial_prompt)
        if forced:
            return forced, (), (prompt_of(forced) or "").strip(), {}
        if not candidates:
            return "", (), self.initial_prompt, {}
        # One prompt would bias every language toward its words: send them per
        # language for the server to use after it picks one.
        prompts = {c: (prompt_of(c) or "").strip() for c in candidates}
        return "", candidates, "", {c: p for c, p in prompts.items() if p}

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16_000) -> TranscriptResult:
        duration_ms = 1000.0 * len(np.asarray(audio).reshape(-1)) / float(sample_rate)
        language, candidates, prompt, prompts = self._request()
        t0 = time.perf_counter()
        out = self.gate.client.asr(
            wav_bytes(audio, sample_rate),
            language=language,
            prompt=prompt,
            model=self.model,
            languages=",".join(candidates),
            prompts=prompts,
        )
        self.last_model = out.get("model")
        heard = str(out.get("language") or "").strip().lower() or None
        try:
            prob = float(out.get("language_prob") or 0.0)
        except (TypeError, ValueError):
            prob = 0.0
        if language:
            heard, prob = language, 1.0
        text = str(out.get("text") or "")
        if heard is None and candidates:
            # Server without language ID: tell the allowed languages apart by their words.
            from pawn_assistant.lang import guess_from_text

            heard, prob = guess_from_text(text, candidates)
        text = clean_transcript(text, prompt or prompts.get(heard or "", ""), heard)
        return TranscriptResult(
            text=text,
            duration_ms=duration_ms,
            infer_ms=(time.perf_counter() - t0) * 1000.0,
            language=heard,
            language_prob=prob,
        )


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
