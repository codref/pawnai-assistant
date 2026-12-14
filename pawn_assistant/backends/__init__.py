"""Remote-first / local-fallback model backends (desktop memory saver).

Factories return the plain local engine when the configured order is
``[local]`` (standalone device), so device mode has zero overhead.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable
from typing import Any

from pawn_assistant.backends.breaker import CircuitBreaker
from pawn_assistant.backends.chain import RemoteGate
from pawn_assistant.backends.config import LOCAL, REMOTE, BackendSettings
from pawn_assistant.backends.edge_client import EdgeClient, EdgeError

logger = logging.getLogger(__name__)


class RemoteHub:
    """One edge client + breaker shared by every remote-first model."""

    def __init__(self, cfg: BackendSettings, client: EdgeClient | None = None) -> None:
        self.cfg = cfg
        self.client = client or EdgeClient(cfg.server_url, cfg.token, cfg.timeouts)
        self.breaker = CircuitBreaker()
        self.gate = self._gate("")  # server-wide: warm-up, "is the server up"
        self.gates = {role: self._gate(role) for role in ("llm", "tts", "asr")}
        # The default language's reply voice (set by make_tts), sent with warm-ups.
        self.warm_voice = cfg.remote_voice

    def _gate(self, role: str) -> RemoteGate:
        return RemoteGate(
            self.client,
            self.breaker,
            down_unreachable_s=self.cfg.down_unreachable_s,
            down_error_s=self.cfg.down_error_s,
            role=role,
        )

    def down(self) -> str | None:
        """Why the server (or one of its roles) is being skipped right now."""
        why = self.gate.unavailable()
        if why is not None:
            return why
        for role, gate in self.gates.items():
            why = gate.unavailable()
            if why is not None:
                return f"{role}: {why}"
        return None

    @classmethod
    def from_settings(cls, settings: Any) -> RemoteHub:
        return cls(BackendSettings.from_settings(settings))

    def warm_async(self, parts: Iterable[str]) -> None:
        """Fire-and-forget ``/edge/warm`` so the server's cold starts overlap the user talking."""
        parts = sorted(set(parts))
        if not parts or self.gate.unavailable() is not None:
            return

        models = [m for m in dict.fromkeys((self.cfg.intent_model, self.cfg.phrase_model)) if m]

        def _run() -> None:
            try:
                extra = {"voice": self.warm_voice} if self.warm_voice and "tts" in parts else {}
                self.client.warm(parts, models=models, asr_model=self.cfg.asr_model, **extra)
            except EdgeError as exc:
                self.gate.failed(exc)

        threading.Thread(target=_run, name="pawn-edge-warm", daemon=True).start()


def make_llm(settings: Any, intents: Iterable[Any], hub: RemoteHub | None = None) -> Any:
    from pawn_assistant.commands.llm import IntentLLM

    hub = hub or RemoteHub.from_settings(settings)
    intents = tuple(intents)
    order = hub.cfg.llm

    def _local() -> IntentLLM:
        return IntentLLM(
            model=settings.intent_model,
            n_threads=settings.intent_threads,
            idle_unload_s=settings.intent_idle_unload_s,
            intents=intents,
        )

    if order == (LOCAL,):
        return _local()
    from pawn_assistant.backends.llm import FallbackLLM, LocalLLM, RemoteIntentLLM

    backends: list[Any] = []
    for name in order:
        if name == REMOTE:
            backends.append(
                RemoteIntentLLM(
                    hub.gates["llm"],
                    intents=intents,
                    intent_model=hub.cfg.intent_model,
                    phrase_model=hub.cfg.phrase_model,
                )
            )
        else:
            backends.append(LocalLLM(_local()))
    return FallbackLLM(backends, local_standby=hub.cfg.local_standby)


def _languages(settings: Any) -> Any:
    fn = getattr(settings, "language_settings", None)
    if callable(fn):
        return fn()
    from pawn_assistant.lang import LanguageSettings

    return LanguageSettings.from_settings(settings)


def make_tts(settings: Any, hub: RemoteHub | None = None, **overrides: Any) -> Any:
    from pawn_assistant.audio.tts import PiperTTS, PiperVoices

    hub = hub or RemoteHub.from_settings(settings)
    langs = _languages(settings)

    def _local() -> Any:
        kw = {
            "voice": settings.tts_voice,
            "length_scale": settings.tts_length_scale,
            "volume": settings.tts_volume,
            "idle_unload_s": settings.tts_idle_unload_s,
            "speaker_id": settings.tts_speaker_id,
        }
        kw.update(overrides)
        if not langs.explicit or "voice" in overrides:
            return PiperTTS(**kw)
        # One Piper voice per language; the default language's voice leads.
        kw["voice"] = langs.voice(langs.default) or kw["voice"]
        rest = {k: v for k, v in kw.items() if k != "voice"}
        return PiperVoices(PiperTTS(**kw), langs.voice, **rest)

    if hub.cfg.tts == (LOCAL,):
        return _local()
    from pawn_assistant.backends.audio import FallbackTTS, RemoteTTS, _Local

    if langs.explicit:
        hub.warm_voice = langs.remote_voice(langs.default) or hub.cfg.remote_voice
    speed = 1.0 / float(settings.tts_length_scale or 1.0)
    backends = [
        RemoteTTS(
            hub.gates["tts"],
            voice=hub.cfg.remote_voice,
            speed=speed,
            language=langs.default if langs.explicit else settings.reply_language,
            voice_for=langs.remote_voice if langs.explicit else None,
        )
        if name == REMOTE
        else _Local(_local())
        for name in hub.cfg.tts
    ]
    return FallbackTTS(backends)


def make_asr(settings: Any, hub: RemoteHub | None = None, tracker: Any = None) -> Any:
    """Remote-first command ASR. ``tracker`` (``LanguageTracker``) makes it
    multilingual: forced language when locked, else language ID among the
    allowed set, with each language's own prompt."""
    from pawn_assistant.pipeline.asr import WhisperASR

    hub = hub or RemoteHub.from_settings(settings)
    prompts = tracker.cfg.prompt if tracker is not None else None

    def _local() -> WhisperASR:
        return WhisperASR(
            model_size=settings.whisper_model,
            compute_type=settings.whisper_compute_type,
            idle_unload_s=settings.whisper_idle_unload_s,
            language=settings.asr_language,
            initial_prompt=settings.asr_initial_prompt,
            vad_filter=settings.asr_vad_filter,
            tracker=tracker,
            prompts=prompts,
        )

    if hub.cfg.asr == (LOCAL,):
        return _local()
    from pawn_assistant.backends.audio import FallbackASR, RemoteASR, _Local

    backends = [
        RemoteASR(
            hub.gates["asr"],
            model=hub.cfg.asr_model,
            language=settings.asr_language,
            initial_prompt=settings.asr_initial_prompt,
            tracker=tracker,
            prompts=prompts,
        )
        if name == REMOTE
        else _Local(_local())
        for name in hub.cfg.asr
    ]
    return FallbackASR(backends)


__all__ = ["BackendSettings", "EdgeClient", "EdgeError", "RemoteHub", "make_asr", "make_llm", "make_tts"]
