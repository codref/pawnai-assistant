"""faster-whisper (int8, CPU) with lazy load / idle unload."""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional

import numpy as np

logger = logging.getLogger(__name__)


@dataclass
class TranscriptResult:
    text: str
    duration_ms: float
    infer_ms: float
    # Language the text was decoded in (None = unknown, e.g. an old server).
    language: Optional[str] = None
    # Confidence of that language (renormalised over the allowed set).
    language_prob: float = 0.0
    # Share of Whisper's raw language ID that falls on the allowed languages
    # (None = not measured). Low = foreign speech or noise, not the user.
    allowed_mass: Optional[float] = None

    @property
    def rtf(self) -> float:
        if self.duration_ms <= 0:
            return 0.0
        return self.infer_ms / self.duration_ms


def _is_prompt_echo(text: str, prompt: str) -> bool:
    """True when *text* is (a long-enough slice of) the initial prompt."""
    words = re.sub(r"[^\w\s]", " ", text.lower()).split()
    if len(words) < 6:
        return False
    return " ".join(words) in " ".join(re.sub(r"[^\w\s]", " ", prompt.lower()).split())


_HALLUCINATIONS = frozenset(
    {
        "sottotitoli creati dalla comunità amara",
        "sottotitoli creati dalla comunità amara.org",
        "sottotitoli e review a cura di qtss",
        "sottotitoli a cura di qtss",
        "sottotitoli e revisione a cura di qtss",
        "thanks for watching",
        "thanks for watching!",
        "thank you for watching",
        "thank you for watching.",
        "sous-titres réalisés par la communauté d'amara.org",
        "sous-titrage st' 501",
        "merci d'avoir regardé cette vidéo !",
        "untertitel im auftrag des zdf, 2017",
        "untertitel der amara.org-community",
        "untertitelung des zdf, 2020",
        "subtítulos realizados por la comunidad de amara.org",
        "subtítulos por la comunidad de amara.org",
        "gracias por ver el video.",
        "legendas pela comunidade amara.org",
    }
)


# Real phrases in English, stock hallucinations when decoding anything else.
_HALLUCINATIONS_UNLESS_EN = frozenset({"thank you", "thanks"})


# Two or more single capital letters in a row: "B B C" (Parakeet spells acronyms out).
_SPELLED_RE = re.compile(r"\b[A-Z](?:[ .]+[A-Z]\b)+\.?")


def join_spelled(text: str) -> str:
    """``"Radio B B C Due"`` → ``"Radio BBC Due"``; ``"N.S.A."`` → ``"NSA"``."""
    return _SPELLED_RE.sub(lambda m: re.sub(r"[ .]", "", m.group(0)), text)


def clean_transcript(text: str, initial_prompt: str = "", language: Optional[str] = None) -> str:
    """Drop Whisper prompt echoes and stock hallucinations (local or remote decode)."""
    text = join_spelled((text or "").strip())
    # On silence/noise Whisper may parrot the prompt back.
    if initial_prompt and _is_prompt_echo(text, initial_prompt):
        return ""
    # Drop Whisper hallucinations that appear on short/noisy tails.
    low = text.lower()
    if low in _HALLUCINATIONS or low.rstrip(".!") in _HALLUCINATIONS:
        return ""
    if language != "en" and low.rstrip(".!") in _HALLUCINATIONS_UNLESS_EN:
        return ""
    return text


class WhisperASR:
    """Lazy faster-whisper wrapper."""

    def __init__(
        self,
        model_size: str = "tiny",
        compute_type: str = "int8",
        idle_unload_s: float = 60.0,
        language: Optional[str] = None,
        initial_prompt: str = "",
        vad_filter: bool = True,
        tracker: Any = None,
        prompts: Any = None,
    ) -> None:
        self.model_size = model_size
        self.compute_type = compute_type
        self.idle_unload_s = idle_unload_s
        # None → faster-whisper autodetection (Italian / English / …).
        self.language = language
        self.initial_prompt = initial_prompt.strip()
        self.vad_filter = vad_filter
        # Multilingual: a ``LanguageTracker`` decides forced language vs detection
        # among the allowed set; ``prompts(lang)`` gives that language's prompt.
        self.tracker = tracker
        self.prompts = prompts
        self._model = None
        self._lock = threading.Lock()
        self._last_used = 0.0
        self._unload_timer: Optional[threading.Timer] = None

    @property
    def resident(self) -> bool:
        return self._model is not None

    def load(self) -> None:
        with self._lock:
            if self._model is not None:
                return
            from faster_whisper import WhisperModel

            logger.info(
                "loading faster-whisper %s (%s)",
                self.model_size,
                self.compute_type,
            )
            self._model = WhisperModel(
                self.model_size,
                device="cpu",
                compute_type=self.compute_type,
            )
            self._last_used = time.monotonic()

    def unload(self) -> None:
        with self._lock:
            if self._model is None:
                return
            logger.info("unloading faster-whisper")
            self._model = None
        from pawn_assistant.memtrim import release_memory

        release_memory("whisper unload")

    def _schedule_unload(self) -> None:
        if self._unload_timer is not None:
            self._unload_timer.cancel()
        if self.idle_unload_s <= 0:
            return

        def _fire() -> None:
            if time.monotonic() - self._last_used >= self.idle_unload_s:
                self.unload()

        self._unload_timer = threading.Timer(self.idle_unload_s, _fire)
        self._unload_timer.daemon = True
        self._unload_timer.start()

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16_000) -> TranscriptResult:
        self.load()
        assert self._model is not None
        # Resampling can overshoot ±1.0; Whisper expects normalised samples.
        wav = np.clip(np.asarray(audio, dtype=np.float32).reshape(-1), -1.0, 1.0)
        duration_ms = 1000.0 * len(wav) / float(sample_rate)
        t0 = time.perf_counter()
        with self._lock:
            language, prob, mass = self._pick_language(wav)
            prompt = self._prompt_for(language)
            segments, info = self._model.transcribe(
                wav,
                language=language,
                beam_size=3,
                best_of=3,
                vad_filter=self.vad_filter,
                vad_parameters={"min_silence_duration_ms": 300, "speech_pad_ms": 200},
                initial_prompt=prompt or None,
                condition_on_previous_text=False,
                without_timestamps=True,
            )
            text = " ".join(seg.text.strip() for seg in segments)
            if language is None:  # free autodetect: report what Whisper chose
                language = getattr(info, "language", None)
                prob = float(getattr(info, "language_probability", 0.0) or 0.0)
            text = clean_transcript(text, prompt, language)
            self._last_used = time.monotonic()
        infer_ms = (time.perf_counter() - t0) * 1000.0
        self._schedule_unload()
        return TranscriptResult(
            text=text,
            duration_ms=duration_ms,
            infer_ms=infer_ms,
            language=language,
            language_prob=prob,
            allowed_mass=mass,
        )

    def _prompt_for(self, language: Optional[str]) -> str:
        if self.prompts is not None and language:
            return (self.prompts(language) or "").strip()
        return self.initial_prompt

    @staticmethod
    def _speech_seconds(wav: np.ndarray, vad: Any) -> float:
        """Seconds of actual speech (Silero, as faster-whisper's own filter):
        a one-word command in a 3 s clip is still a short clip."""
        try:
            from faster_whisper.vad import get_speech_timestamps

            spans = get_speech_timestamps(wav, vad)
        except Exception:  # noqa: BLE001
            return len(wav) / 16_000.0
        return sum(s["end"] - s["start"] for s in spans) / 16_000.0

    def _pick_language(self, wav: np.ndarray) -> tuple[Optional[str], float, Optional[float]]:
        """(language to decode in, its probability, allowed-set mass).

        Language None = let Whisper detect freely; mass None = not measured."""
        if self.tracker is None:
            return self.language, 1.0 if self.language else 0.0, None
        forced, candidates = self.tracker.asr_plan()
        if forced or not candidates:
            return forced, 1.0 if forced else 0.0, None
        try:
            from faster_whisper.vad import VadOptions

            # detect_language (unlike transcribe) wants VadOptions, not a dict.
            vad = VadOptions(min_silence_duration_ms=300, speech_pad_ms=200)
            _lang, _p, all_probs = self._model.detect_language(
                wav, vad_filter=self.vad_filter, vad_parameters=vad
            )
        except Exception as exc:  # noqa: BLE001 — e.g. VAD found no speech at all
            logger.warning("language detection failed (%s) — using %s", exc, self.tracker.prior())
            return self.tracker.prior(), 0.0, None
        probs = {str(code): float(p) for code, p in (all_probs or ())}
        from pawn_assistant.lang import SHORT_CLIP_S

        speech_s = self._speech_seconds(wav, vad)
        language, prob = self.tracker.choose(probs, short=speech_s < SHORT_CLIP_S)
        logger.debug(
            "language id: %s %.2f (top %s)",
            language,
            prob,
            ", ".join(f"{c}={probs.get(c, 0.0):.2f}" for c in candidates),
        )
        mass = sum(probs.get(c, 0.0) for c in candidates)
        return language, prob, mass
