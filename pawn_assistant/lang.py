"""Languages PAWN understands and speaks, and which one the current turn uses.

``languages:`` in the YAML lists the allowed set; every utterance is assigned
one of them (Whisper language ID restricted to that set, or the user's lock),
and that language drives the reply text, the phrasing prompt, pawn-server and
the TTS voice. Without a ``languages:`` section the old single-language
behaviour (``asr.language`` / ``intent.reply_language``) is kept unchanged.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

AUTO = "auto"

LANG_NAMES: dict[str, str] = {
    "it": "Italian",
    "en": "English",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
    "pt": "Portuguese",
    "nl": "Dutch",
    "pl": "Polish",
    "ro": "Romanian",
    "ru": "Russian",
    "uk": "Ukrainian",
    "sv": "Swedish",
    "ja": "Japanese",
    "zh": "Chinese",
}

# Spoken names → code, for "parla in inglese" / "speak French" / "parle italien".
LANG_ALIASES: dict[str, str] = {
    "italiano": "it", "italiana": "it", "italian": "it", "italien": "it", "italienisch": "it",
    "inglese": "en", "english": "en", "anglais": "en", "englisch": "en", "ingles": "en",
    "francese": "fr", "french": "fr", "francais": "fr", "franzosisch": "fr", "frances": "fr",
    "tedesco": "de", "german": "de", "allemand": "de", "deutsch": "de", "aleman": "de",
    "spagnolo": "es", "spanish": "es", "espagnol": "es", "spanisch": "es", "espanol": "es",
    "portoghese": "pt", "portuguese": "pt", "portugais": "pt", "portugues": "pt",
    "olandese": "nl", "dutch": "nl", "neerlandais": "nl",
    "polacco": "pl", "polish": "pl",
    "rumeno": "ro", "romanian": "ro",
    "russo": "ru", "russian": "ru",
    "ucraino": "uk", "ukrainian": "uk",
    "svedese": "sv", "swedish": "sv",
    "giapponese": "ja", "japanese": "ja",
    "cinese": "zh", "chinese": "zh",
}

# Biases Whisper toward command vocabulary, one prompt per language.
DEFAULT_ASR_PROMPTS: dict[str, str] = {
    "it": (
        "Comandi vocali: che ore sono, che giorno è oggi, imposta un timer "
        "di cinque minuti, quanto manca al timer, annulla il timer, "
        "annota, segnati, ricordami di, promemoria."
    ),
    "en": (
        "Voice commands: what time is it, what day is it today, set a timer "
        "for five minutes, how long is left on the timer, cancel the timer, "
        "note down, remind me to."
    ),
    "fr": (
        "Commandes vocales : quelle heure est-il, quel jour sommes-nous, mets un "
        "minuteur de cinq minutes, combien de temps reste-t-il, annule le minuteur."
    ),
    "de": (
        "Sprachbefehle: wie spät ist es, welcher Tag ist heute, stell einen Timer "
        "auf fünf Minuten, wie lange läuft der Timer noch, Timer abbrechen."
    ),
    "es": (
        "Comandos de voz: qué hora es, qué día es hoy, pon un temporizador de "
        "cinco minutos, cuánto falta para el temporizador, cancela el temporizador."
    ),
}

# Piper voices (rhasspy/piper-voices) used when a language sets none.
DEFAULT_PIPER_VOICES: dict[str, str] = {
    "it": "it_IT-paola-medium",
    "en": "en_US-lessac-medium",
    "fr": "fr_FR-siwis-medium",
    "de": "de_DE-thorsten-medium",
    "es": "es_ES-davefx-medium",
    "pt": "pt_BR-faber-medium",
    "nl": "nl_NL-mls-medium",
    "pl": "pl_PL-gosia-medium",
    "ru": "ru_RU-irina-medium",
    "uk": "uk_UA-ukrainian_tts-medium",
    "sv": "sv_SE-nst-medium",
    "zh": "zh_CN-huayan-medium",
}


def lang_name(code: str) -> str:
    return LANG_NAMES.get((code or "").lower()[:2], code or "English")


def resolve_alias(word: str) -> str | None:
    """``inglese`` / ``english`` / ``en`` → ``en`` (None when unknown)."""
    w = re.sub(r"[^a-z]", "", _fold(word))
    if w in LANG_NAMES:
        return w
    return LANG_ALIASES.get(w)


def _fold(text: str) -> str:
    import unicodedata

    text = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def _code(value: Any) -> str | None:
    s = str(value or "").strip().lower().replace("-", "_")
    if not s or s in ("auto", "none", "null"):
        return None
    return s.split("_")[0]


# ---------------------------------------------------------------------- settings


@dataclass
class LanguageProfile:
    code: str
    asr_prompt: str = ""
    tts_voice: str = ""
    remote_voice: str = ""
    persona: str = ""


@dataclass
class LanguageSettings:
    """The resolved ``languages:`` section (or the legacy single-language one)."""

    # Empty = legacy free autodetect (``asr.language: null`` and no ``languages:``).
    allowed: tuple[str, ...] = ("it",)
    default: str = "it"
    profiles: dict[str, LanguageProfile] = field(default_factory=dict)
    # Renormalised (over ``allowed``) probability needed to leave the prior language.
    min_prob: float = 0.6
    # Same, while a conversation holds the floor (short "ok"s must not flip it).
    floor_min_prob: float = 0.85
    # How long the last turn's language stays the prior.
    sticky_s: float = 120.0
    # Startup mode: "auto" or a language code (the HUD / voice can change it).
    lock: str = AUTO
    # True when built from a ``languages:`` section (multilingual mode).
    explicit: bool = False

    def profile(self, lang: str | None) -> LanguageProfile:
        if not self.explicit and self.profiles:
            # Legacy single-language setup: one prompt / voice / persona for everything.
            return next(iter(self.profiles.values()))
        code = _code(lang) or self.default
        return self.profiles.get(code) or LanguageProfile(code)

    def prompt(self, lang: str | None) -> str:
        return self.profile(lang).asr_prompt

    def voice(self, lang: str | None) -> str:
        return self.profile(lang).tts_voice

    def remote_voice(self, lang: str | None) -> str:
        return self.profile(lang).remote_voice

    def persona(self, lang: str | None) -> str:
        return self.profile(lang).persona

    @classmethod
    def from_settings(cls, settings: Any) -> LanguageSettings:
        raw = getattr(settings, "languages", None) or {}
        if not isinstance(raw, Mapping):
            raw = {}
        legacy_lang = _code(getattr(settings, "asr_language", None))
        reply_lang = _code(getattr(settings, "reply_language", None)) or "it"
        legacy_prompt = str(getattr(settings, "asr_initial_prompt", "") or "").strip()
        tts_voice = str(getattr(settings, "tts_voice", "") or "")
        remote_voice = str((getattr(settings, "backends", None) or {}).get("remote_voice") or "")
        persona = str(getattr(settings, "phrase_persona", "") or "")

        allowed_raw = raw.get("allowed")
        if isinstance(allowed_raw, str):
            allowed_raw = allowed_raw.split(",")
        allowed = tuple(dict.fromkeys(c for c in (_code(x) for x in (allowed_raw or ())) if c))

        if not allowed:
            # Legacy: one language (or free autodetect), every knob as before.
            profile = LanguageProfile(reply_lang, legacy_prompt, tts_voice, remote_voice, persona)
            # The turn language stays reply_language, as before.
            return cls(
                allowed=(legacy_lang,) if legacy_lang else (),
                default=reply_lang,
                profiles={reply_lang: profile},
                explicit=False,
            )

        if legacy_lang:
            logger.info("languages.allowed is set: asr.language=%s is ignored", legacy_lang)

        def _map(key: str) -> dict[str, str]:
            m = raw.get(key)
            return {(_code(k) or ""): str(v or "") for k, v in m.items()} if isinstance(m, Mapping) else {}

        prompts, voices, remote_voices, personas = (
            _map("prompts"), _map("voices"), _map("remote_voices"), _map("personas")
        )
        profiles: dict[str, LanguageProfile] = {}
        for code in allowed:
            voice = voices.get(code, "")
            if not voice and tts_voice and _code(tts_voice) == code:
                voice = tts_voice  # tts.voice already speaks this language
            if code in prompts:
                prompt = prompts[code]
            else:
                prompt = legacy_prompt if legacy_prompt and _guess_prompt_lang(legacy_prompt) == code else ""
                prompt = prompt or DEFAULT_ASR_PROMPTS.get(code, "")
            profiles[code] = LanguageProfile(
                code,
                asr_prompt=prompt.strip(),
                tts_voice=voice or DEFAULT_PIPER_VOICES.get(code, ""),
                remote_voice=remote_voices.get(code, "") or (remote_voice if code == allowed[0] else ""),
                persona=personas.get(code, "") or (persona if code == allowed[0] else ""),
            )
        lock = _code(raw.get("lock")) or AUTO
        if lock != AUTO and lock not in allowed:
            logger.warning("languages.lock=%s is not in languages.allowed — using auto", lock)
            lock = AUTO
        return cls(
            allowed=allowed,
            default=allowed[0],
            profiles=profiles,
            min_prob=float(raw.get("detect_min_prob", 0.6)),
            floor_min_prob=float(raw.get("floor_min_prob", 0.85)),
            sticky_s=float(raw.get("sticky_s", 120.0)),
            lock=lock,
            explicit=True,
        )


def _guess_prompt_lang(prompt: str) -> str | None:
    lang, _ = guess_from_text(prompt, tuple(DEFAULT_ASR_PROMPTS))
    return lang


# ---------------------------------------------------------------- text guess

# Short, frequent function words and command verbs: enough to tell the allowed
# languages apart on a transcript when the ASR backend did not say which
# language it heard (Parakeet never does).
_STOPWORDS: dict[str, frozenset[str]] = {
    "it": frozenset(["il", "lo", "la", "gli", "le", "di", "che", "è", "e", "un", "una", "per", "non", "mi", "ci", "sono", "ho", "hai", "del", "della", "al", "alla", "con", "come", "cosa", "quanto", "dimmi", "metti", "accendi", "spegni", "ore", "oggi",
                     "dalla", "dal", "nella", "nel", "sul", "sulla", "dei", "delle", "quello", "quella", "questo", "questa", "qualcosa", "quale", "quali", "dove", "perché", "anche", "più", "fammi", "riproduci", "ascolta", "ascoltiamo", "apri", "chiudi", "imposta", "annulla", "ferma", "raccontami", "vorrei", "voglio", "facciamo", "parliamo", "abbiamo", "posso", "puoi"]),
    "en": frozenset(["the", "a", "an", "is", "are", "what", "how", "to", "of", "and", "in", "on", "for", "you", "it", "me", "my", "please", "set", "turn", "time", "today", "i", "do", "can",
                     "from", "with", "this", "that", "some", "which", "where", "there", "tell", "play", "open", "close", "cancel", "want", "would", "like", "we", "have"]),
    "fr": frozenset(["le", "la", "les", "de", "des", "du", "et", "est", "un", "une", "que", "qui", "pour", "pas", "je", "tu", "il", "vous", "me", "mets", "quelle", "quel", "heure", "aujourd", "hui", "c"]),
    "de": frozenset(["der", "die", "das", "und", "ist", "ein", "eine", "nicht", "ich", "du", "wie", "spät", "was", "mir", "bitte", "auf", "zu", "den", "mit", "heute", "es"]),
    "es": frozenset(["el", "la", "los", "las", "de", "que", "y", "es", "un", "una", "por", "para", "no", "me", "qué", "cuánto", "hora", "hoy", "pon", "dime", "está"]),
    "pt": frozenset(["o", "a", "os", "as", "de", "que", "e", "é", "um", "uma", "para", "não", "me", "que", "horas", "hoje", "está", "você", "do", "da"]),
}


def guess_from_text(text: str, allowed: Iterable[str]) -> tuple[str | None, float]:
    """Best allowed language by stop-word overlap → (code, share of hits). (None, 0) when unsure."""
    words = re.findall(r"[\w']+", (text or "").lower())
    words = [w for part in words for w in part.split("'") if w]
    if not words:
        return None, 0.0
    scores = {}
    known = {code: _STOPWORDS[code] for code in allowed if _STOPWORDS.get(code)}
    unique = set(words)
    for code, vocab in known.items():
        scores[code] = sum(1 for w in unique if w in vocab)
    # A command that quotes a title in another language ("riproduci stress
    # fracture from the library") is framed by its first known word: it counts
    # three times, so the quoted words alone do not flip the reply language.
    first = next((w for w in words if any(w in v for v in known.values())), None)
    if first is not None:
        for code, vocab in known.items():
            if first in vocab:
                scores[code] += 2
    if not scores:
        return None, 0.0
    total = sum(scores.values())
    best = max(scores, key=scores.get)
    if total == 0 or scores[best] == 0:
        return None, 0.0
    # Tie → unsure.
    if sum(1 for v in scores.values() if v == scores[best]) > 1:
        return None, 0.0
    return best, scores[best] / total


# ---------------------------------------------------------------- tracker


# Clips with less speech than this (Silero spans, ~0.4 s of padding included)
# carry too little for a confident language ID: switching needs floor_min_prob.
SHORT_CLIP_S = 2.0


class LanguageTracker:
    """Picks each turn's language and holds the user's lock.

    ASR engines ask :meth:`asr_plan` what to do (forced language or a
    candidate set), :meth:`choose` to turn Whisper's language probabilities
    into one allowed language, and the loop calls :meth:`commit` with the
    result to make it the turn's language.
    """

    def __init__(
        self,
        cfg: LanguageSettings,
        *,
        clock: Callable[[], float] = time.monotonic,
        on_change: Callable[[dict], None] | None = None,
    ) -> None:
        self.cfg = cfg
        self.clock = clock
        self.on_change = on_change
        self._lock = threading.Lock()
        self._mode = cfg.lock if cfg.lock in cfg.allowed else AUTO
        self._current = self._mode if self._mode != AUTO else cfg.default
        self._at = float("-inf")
        self.last_detected: str | None = None
        self.last_prob: float = 0.0
        self.last_kept: bool = False
        # Set by the loop while a conversation holds the floor.
        self.in_conversation: Callable[[], bool] = lambda: False

    # -- state ------------------------------------------------------------

    @property
    def allowed(self) -> tuple[str, ...]:
        return self.cfg.allowed

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def current(self) -> str:
        return self._current

    @property
    def multilingual(self) -> bool:
        return len(self.cfg.allowed) > 1

    def set_mode(self, mode: str) -> bool:
        """``auto`` or an allowed code. False when *mode* is not allowed."""
        code = AUTO if str(mode or "").strip().lower() == AUTO else _code(mode)
        if code is None or (code != AUTO and code not in self.cfg.allowed):
            return False
        with self._lock:
            self._mode = code
            if code != AUTO:
                self._current = code
                self._at = self.clock()
        logger.info("language mode → %s", code)
        self._notify()
        return True

    def prior(self) -> str:
        if self._mode != AUTO:
            return self._mode
        if self.clock() - self._at <= self.cfg.sticky_s:
            return self._current
        return self.cfg.default

    def asr_plan(self) -> tuple[str | None, tuple[str, ...]]:
        """(forced language, candidates). Forced None + no candidates = free autodetect."""
        if self._mode != AUTO:
            return self._mode, ()
        if len(self.cfg.allowed) == 1:
            return self.cfg.allowed[0], ()
        if not self.cfg.allowed:
            return None, ()
        return None, self.cfg.allowed

    def threshold(self, *, short: bool = False) -> float:
        """Confidence needed to leave the prior language. Short clips ("basta",
        "ok") and conversations use the stricter ``floor_min_prob``."""
        if short or self.in_conversation():
            return max(self.cfg.min_prob, self.cfg.floor_min_prob)
        return self.cfg.min_prob

    def choose(self, probs: Mapping[str, float], *, short: bool = False) -> tuple[str, float]:
        """Whisper's language probabilities → (allowed language, renormalised prob)."""
        prior = self.prior()
        allowed = self.cfg.allowed or tuple(probs)
        sub = {c: float(probs.get(c, 0.0)) for c in allowed}
        total = sum(sub.values())
        if total <= 0:
            return prior, 0.0
        best = max(sub, key=sub.get)
        prob = sub[best] / total
        if best != prior and prob < self.threshold(short=short):
            return prior, sub.get(prior, 0.0) / total
        return best, prob

    def commit(self, lang: str | None, prob: float = 1.0, *, short: bool = False) -> str:
        """Make *lang* (from the ASR) the turn's language; returns the one used.

        The switch threshold is applied again here, so a remote server's or a
        text guess's pick gets the same stickiness as local :meth:`choose`.
        """
        prior = self.prior()
        code = _code(lang)
        with self._lock:
            self.last_detected, self.last_prob = code, float(prob or 0.0)
            if self._mode != AUTO:
                turn = self._mode
            elif not self.cfg.explicit:
                turn = self.cfg.default  # legacy: replies always in reply_language
            elif code is None or (self.cfg.allowed and code not in self.cfg.allowed) or code != prior and float(prob or 0.0) < self.threshold(short=short):
                turn = prior
            else:
                turn = code
            self.last_kept = code is not None and turn != code
            changed = turn != self._current
            self._current = turn
            self._at = self.clock()
        if changed:
            logger.info("turn language → %s (detected %s %.2f)", turn, code, prob or 0.0)
        self._notify()
        return turn

    def snapshot(self) -> dict[str, Any]:
        return {
            "type": "language",
            "mode": self._mode,
            "current": self._current,
            "allowed": list(self.cfg.allowed),
            "detected": self.last_detected,
            "prob": round(self.last_prob, 3),
            "kept": self.last_kept,
        }

    def _notify(self) -> None:
        if self.on_change is None:
            return
        try:
            self.on_change(self.snapshot())
        except Exception:
            logger.exception("language change listener failed")


__all__ = [
    "AUTO",
    "DEFAULT_ASR_PROMPTS",
    "DEFAULT_PIPER_VOICES",
    "LANG_ALIASES",
    "LANG_NAMES",
    "LanguageProfile",
    "LanguageSettings",
    "LanguageTracker",
    "guess_from_text",
    "lang_name",
    "resolve_alias",
]
