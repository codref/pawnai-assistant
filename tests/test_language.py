"""Multilingual turns: language settings, tracker, ASR language ID, replies, lock."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from pawn_assistant.backends.audio import FallbackTTS, RemoteASR, _Local
from pawn_assistant.commands.base import CommandContext
from pawn_assistant.commands.builtin.core import CoreCommand, match_language
from pawn_assistant.commands.phrasing import (
    PhraseSettings,
    ReplyPhraser,
    build_phrase_prompt,
    facts_kept,
    meaning_kept,
)
from pawn_assistant.commands.text import normalize, strip_fillers
from pawn_assistant.config import Settings
from pawn_assistant.lang import (
    AUTO,
    LanguageTracker,
    guess_from_text,
    resolve_alias,
)
from pawn_assistant.pipeline.asr import TranscriptResult, WhisperASR, clean_transcript


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _tracker(allowed=("it", "en", "fr"), **kw) -> LanguageTracker:
    cfg = Settings(languages={"allowed": list(allowed), **kw}).language_settings()
    return LanguageTracker(cfg, clock=Clock())


# ------------------------------------------------------------------ settings


def test_legacy_settings_keep_single_language_behaviour() -> None:
    s = Settings(asr_language="it", reply_language="it", tts_voice="it_IT-paola-medium")
    cfg = s.language_settings()
    assert not cfg.explicit and cfg.allowed == ("it",) and cfg.default == "it"
    assert cfg.prompt("en") == s.asr_initial_prompt  # one prompt for everything
    assert cfg.voice("fr") == "it_IT-paola-medium"
    t = LanguageTracker(cfg)
    assert t.asr_plan() == ("it", ())
    assert t.commit("en", 0.99) == "it"  # replies stay in reply_language

    free = Settings(asr_language=None, reply_language="en").language_settings()
    assert free.allowed == () and LanguageTracker(free).asr_plan() == (None, ())


def test_languages_section_builds_profiles() -> None:
    s = Settings(
        tts_voice="it_IT-paola-medium",
        languages={"allowed": ["it", "EN", "fr_FR"], "voices": {"en": "en_GB-alan-medium"}, "lock": "fr"},
    )
    cfg = s.language_settings()
    assert cfg.explicit and cfg.allowed == ("it", "en", "fr") and cfg.default == "it"
    assert cfg.voice("it") == "it_IT-paola-medium"  # tts.voice already speaks Italian
    assert cfg.voice("en") == "en_GB-alan-medium"
    assert cfg.voice("fr") == "fr_FR-siwis-medium"
    assert "Comandi vocali" in cfg.prompt("it") and "Voice commands" in cfg.prompt("en")
    assert cfg.lock == "fr"
    assert Settings(languages={"allowed": ["it"], "lock": "de"}).language_settings().lock == AUTO


def test_aliases_and_text_guess() -> None:
    assert resolve_alias("Inglese") == "en" and resolve_alias("français") == "fr"
    assert resolve_alias("klingon") is None
    assert guess_from_text("what time is it", ("it", "en"))[0] == "en"
    assert guess_from_text("che ore sono", ("it", "en"))[0] == "it"
    assert guess_from_text("ok", ("it", "en")) == (None, 0.0)
    # Parakeet keeps quoted English titles: the Italian command still frames the turn.
    assert guess_from_text("Riproduci stress fracture from the from the library.", ("it", "en"))[0] == "it"
    assert guess_from_text("Play some jazz from the library", ("it", "en"))[0] == "en"


def test_clean_transcript_joins_spelled_acronyms() -> None:
    from pawn_assistant.pipeline.asr import clean_transcript

    assert clean_transcript("Riproduce B B C Radio Due.") == "Riproduce BBC Radio Due."
    assert clean_transcript("Ascoltiamo quello dell'N.S.A.") == "Ascoltiamo quello dell'NSA"
    assert clean_transcript("E poi A") == "E poi A"


# ------------------------------------------------------------------- tracker


def test_choose_restricts_to_allowed_and_keeps_prior_when_unsure() -> None:
    t = _tracker(("it", "en"))
    # Spanish wins overall but is not allowed: Italian among it/en.
    assert t.choose({"es": 0.5, "it": 0.3, "en": 0.2}) == ("it", pytest.approx(0.6))
    # English barely ahead of the Italian prior → keep Italian.
    assert t.choose({"en": 0.5, "it": 0.4})[0] == "it"
    assert t.choose({"en": 0.8, "it": 0.1})[0] == "en"


def test_commit_is_sticky_then_decays_to_default() -> None:
    t = _tracker(("it", "en"), sticky_s=60)
    assert t.commit("en", 0.9) == "en"
    assert t.prior() == "en"
    assert t.commit("it", 0.55) == "en" and t.last_kept  # not sure enough to switch back
    t.clock.t += 61
    assert t.prior() == "it"  # default again after sticky_s


def test_short_clips_need_more_confidence() -> None:
    t = _tracker(("it", "en"))
    assert t.choose({"en": 0.82, "it": 0.18}, short=True)[0] == "it"  # "Basta!" heard as English
    assert t.choose({"en": 0.9, "it": 0.1}, short=True)[0] == "en"
    assert t.commit("en", 0.82, short=True) == "it"


def test_conversation_raises_switch_threshold() -> None:
    t = _tracker(("it", "en"))
    t.in_conversation = lambda: True
    assert t.commit("en", 0.8) == "it"
    t.in_conversation = lambda: False
    assert t.commit("en", 0.8) == "en"


def test_lock_forces_language_and_notifies() -> None:
    seen = []
    t = _tracker(("it", "en"))
    t.on_change = seen.append
    assert not t.set_mode("de")
    assert t.set_mode("en")
    assert t.asr_plan() == ("en", ())
    assert t.commit("it", 0.99) == "en"
    assert t.set_mode("auto") and t.asr_plan() == (None, ("it", "en"))
    assert seen[0]["mode"] == "en" and seen[-1]["type"] == "language"


# ----------------------------------------------------------------------- ASR


class _FakeWhisper:
    def __init__(self, probs) -> None:
        self.probs = probs
        self.detect_calls = 0
        self.decoded_with: list[tuple] = []

    def detect_language(self, wav, **kw):
        self.detect_calls += 1
        top = max(self.probs, key=self.probs.get)
        return top, self.probs[top], sorted(self.probs.items(), key=lambda kv: -kv[1])

    def transcribe(self, wav, language=None, initial_prompt=None, **kw):
        self.decoded_with.append((language, initial_prompt))
        info = SimpleNamespace(language=language or "es", language_probability=0.4)
        return iter([SimpleNamespace(text=" hello ")]), info


def _whisper(model, tracker, speech_s=3.0) -> WhisperASR:
    asr = WhisperASR(tracker=tracker, prompts=tracker.cfg.prompt, idle_unload_s=0)
    asr._model = model
    asr._speech_seconds = lambda wav, vad: speech_s
    return asr


def test_whisper_detects_among_allowed_then_decodes_with_that_prompt() -> None:
    t = _tracker(("it", "en"))
    model = _FakeWhisper({"es": 0.5, "en": 0.35, "it": 0.15})
    res = _whisper(model, t).transcribe(np.zeros(16000, dtype=np.float32))
    assert res.language == "en" and res.language_prob == pytest.approx(0.7)
    lang, prompt = model.decoded_with[-1]
    assert lang == "en" and prompt.startswith("Voice commands")


def test_whisper_short_clip_keeps_prior_unless_sure() -> None:
    t = _tracker(("it", "en"))
    model = _FakeWhisper({"en": 0.82, "it": 0.18})  # a lone "Basta!"
    assert _whisper(model, t, speech_s=0.6).transcribe(np.zeros(16000, dtype=np.float32)).language == "it"
    assert _whisper(model, t, speech_s=2.5).transcribe(np.zeros(16000, dtype=np.float32)).language == "en"


def test_whisper_locked_or_single_language_skips_detection() -> None:
    t = _tracker(("it", "en"))
    t.set_mode("it")
    model = _FakeWhisper({"en": 0.9, "it": 0.1})
    res = _whisper(model, t).transcribe(np.zeros(16000, dtype=np.float32))
    assert model.detect_calls == 0 and res.language == "it"
    assert model.decoded_with[-1][0] == "it"


def test_whisper_detection_failure_uses_prior() -> None:
    t = _tracker(("it", "en"))
    model = _FakeWhisper({"en": 1.0})
    model.detect_language = lambda *a, **k: (_ for _ in ()).throw(ValueError("no speech"))
    res = _whisper(model, t).transcribe(np.zeros(16000, dtype=np.float32))
    assert res.language == "it" and res.language_prob == 0.0


def test_thank_you_is_real_only_in_english() -> None:
    assert clean_transcript("Thank you.", "", "en") == "Thank you."
    assert clean_transcript("Thank you.", "", "it") == ""
    assert clean_transcript("Sous-titres réalisés par la communauté d'Amara.org", "", "fr") == ""


class _Gate:
    def __init__(self, reply) -> None:
        self.reply = reply
        self.sent: dict = {}
        self.client = self

    def unavailable(self):
        return None

    def asr(self, wav, **kw):
        self.sent = kw
        return self.reply


def test_remote_asr_without_server_language_guesses_from_text() -> None:
    t = _tracker(("it", "en"))
    gate = _Gate({"text": "what time is it", "model": "small"})
    res = RemoteASR(gate, tracker=t, prompts=t.cfg.prompt).transcribe(np.zeros(16000, dtype=np.float32))
    assert gate.sent["languages"] == "it,en" and gate.sent["language"] == ""
    assert set(gate.sent["prompts"]) == {"it", "en"}
    assert res.language == "en"


def test_remote_asr_locked_sends_one_language() -> None:
    t = _tracker(("it", "en"))
    t.set_mode("en")
    gate = _Gate({"text": "hello", "language": "en", "language_prob": 0.99})
    res = RemoteASR(gate, tracker=t, prompts=t.cfg.prompt).transcribe(np.zeros(16000, dtype=np.float32))
    assert gate.sent["language"] == "en" and gate.sent["languages"] == ""
    assert gate.sent["prompt"].startswith("Voice commands")
    assert (res.language, res.language_prob) == ("en", 1.0)


# ----------------------------------------------------------------------- TTS


def test_fallback_tts_passes_language_to_voice_pool() -> None:
    from pawn_assistant.audio.tts import PiperTTS, PiperVoices, Speech

    made: list[str] = []

    class _Piper(PiperTTS):
        def synthesize(self, text, lang=None):
            made.append(self.voice)
            return Speech(b"\x00\x00", 22050, 1.0)

    import pawn_assistant.audio.tts as tts_mod

    real = tts_mod.PiperTTS
    tts_mod.PiperTTS = _Piper
    try:
        cfg = Settings(languages={"allowed": ["it", "en"]}).language_settings()
        pool = PiperVoices(_Piper(voice=cfg.voice("it")), cfg.voice, idle_unload_s=0)
        tts = FallbackTTS([_Local(pool)])
        tts.synthesize("ciao", "it")
        tts.synthesize("hello", "en")
        tts.synthesize("default")
    finally:
        tts_mod.PiperTTS = real
    assert made == ["it_IT-paola-medium", "en_US-lessac-medium", "it_IT-paola-medium"]


# ------------------------------------------------------------------- replies


def test_ctx_t_falls_back_to_english_for_other_languages() -> None:
    ctx = CommandContext(lang="fr")
    assert ctx.t("ciao", "hello") == "hello"
    assert ctx.t("ciao", "hello", fr="salut") == "salut"
    assert CommandContext(lang="it").t("ciao", "hello", fr="salut") == "ciao"


def test_phrase_prompt_and_guard_for_translated_replies() -> None:
    prompt = build_phrase_prompt("You are PAWN.", "fr")
    assert "Always reply in French" in prompt and "translate" in prompt
    assert "Always reply in Italian" in build_phrase_prompt("Sei PAWN.", "it")
    canonical = "Today is Monday, March 3, 2025."
    reply = "Nous sommes lundi 3 mars 2025."
    assert not facts_kept(reply, canonical)
    assert facts_kept(reply, canonical, translated=True)
    assert meaning_kept("Il n'y a pas de minuteur.", "No timer is running, nothing to cancel.")
    assert meaning_kept("Minuteur de 5 minutes.", "Timer set for 5 minutes.")


class _LLM:
    def __init__(self, text) -> None:
        self.text = text
        self.messages = None

    def stream_chat(self, messages, **kw):
        self.messages = messages
        yield self.text


def test_phraser_uses_turn_language() -> None:
    llm = _LLM("Il est 14 h 35.\n")
    ph = ReplyPhraser(llm, PhraseSettings(lang="it", persona="Sei PAWN."))
    text, stats = ph.phrase("time.now", "quelle heure est-il", "It's 14:35.", lang="fr")
    assert stats.phrased and text == "Il est 14 h 35."
    assert "Always reply in French" in llm.messages[0]["content"]
    assert llm.messages[-1]["content"].endswith("REPLY IN: French")


# --------------------------------------------------------------- voice lock


@pytest.mark.parametrize(
    ("said", "want"),
    [
        ("parla in inglese", "en"),
        ("passa all'italiano", "it"),
        ("speak French", "fr"),
        ("Switch to English.", "en"),
        ("Puoi parlare inglese?", "en"),
        ("can you speak English please", "en"),
        ("parliamo in francese", "fr"),
        ("lingua automatica", "auto"),
        ("detect the language", "auto"),
    ],
)
def test_language_fast_match(said, want) -> None:
    hit = match_language(strip_fillers(normalize(said)))
    assert hit is not None and hit.slots == {"language": want}


def test_language_switch_wins_over_conversation_floor() -> None:
    # raw_match runs before the floor owner sees the utterance (router._classify_floor).
    hit = CoreCommand().raw_match("Switch to English.")
    assert hit is not None and hit.slots == {"language": "en"}
    assert CoreCommand().raw_match("parliamo dell'Italia") is None


def test_language_set_handler() -> None:
    modes: list[str] = []
    ctx = CommandContext(lang="it")
    ctx.languages = lambda: ("it", "en", "fr")

    def _set(mode):
        if mode not in ("auto", "it", "en", "fr"):
            return False
        modes.append(mode)
        if mode != "auto":
            ctx.lang = mode
        return True

    ctx.set_language = _set
    core = CoreCommand()
    assert core.language_set({"language": "fr"}, ctx) == "D'accord, je parle français."
    assert core.language_set({"language": "auto"}, ctx).startswith("Automatic language")
    assert "Enabled languages" in core.language_set({"language": "klingon"}, ctx)
    assert modes == ["fr", "auto"]


def test_loop_set_language_persists_and_updates_ctx() -> None:
    from pawn_assistant.pipeline.loop import WakeLoop

    saved: dict = {}
    loop = WakeLoop.__new__(WakeLoop)
    loop.language = _tracker(("it", "en"))
    loop.ctx = CommandContext(lang="it")
    loop.commands = SimpleNamespace(
        state_set=lambda cmd, key, value: saved.__setitem__((cmd, key), value),
        state_get=lambda cmd, key, default=None: saved.get((cmd, key), default),
    )
    assert loop.set_language("en") and loop.ctx.lang == "en"
    assert saved == {("core", "language_lock"): "en"}
    assert not loop.set_language("de")
    assert loop.language_state()["mode"] == "en"

    # Restart: the saved lock comes back.
    loop.language = _tracker(("it", "en"))
    loop._restore_language_lock()
    assert loop.language.mode == "en" and loop.ctx.lang == "en"


def test_loop_turn_language_commits_result() -> None:
    from pawn_assistant.pipeline.loop import WakeLoop, _text_lang

    loop = WakeLoop.__new__(WakeLoop)
    loop.language = _tracker(("it", "en", "fr"))
    loop.ctx = CommandContext(lang="it")
    assert loop._turn_language(TranscriptResult("quelle heure", 1, 1, "fr", 0.9)) == "fr"
    assert loop.ctx.lang == "fr"
    # Unphrased replies: English fallback text → English voice; French text → French voice.
    assert _text_lang("It's 14:35.", "fr") == "en"
    assert _text_lang("D'accord, je parle français.", "fr") == "fr"
    assert _text_lang("Sono le 9.", "it") == "it"
