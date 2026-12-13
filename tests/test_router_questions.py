"""Cues mid-conversation, questions for a missing detail, slots taken from the words."""

from dataclasses import dataclass
from datetime import datetime

import pytest

from pawn_assistant.commands import CommandContext, CommandRouter
from pawn_assistant.commands.base import SLOT_INT, Command, intent
from pawn_assistant.commands.registry import CommandRegistry, discover_builtin
from pawn_assistant.commands.text import cue_matches, normalize


@dataclass
class _Parse:
    intent: str
    slots: dict


class FakeLLM:
    resident = True

    def __init__(self, intent="unknown", slots=None):
        self.intent, self.slots = intent, slots or {}
        self.calls = []

    def parse(self, text):
        self.calls.append(text)
        return _Parse(self.intent, dict(self.slots))


class Talk(Command):
    """A conversation that holds the floor once started."""

    name = "talk"
    order = 95

    def __init__(self):
        super().__init__()
        self.heard, self.asides = [], []

    @intent("talk.start", "the user wants to chat", examples=("facciamo due chiacchiere",))
    def start(self, slots, ctx):
        ctx.floor = self.name
        return "Dimmi."

    def converse(self, text, ctx):
        self.heard.append(text)
        return "Interessante."

    def on_floor_aside(self, text, reply, source, ctx):
        self.asides.append((text, source))


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def make():
    made = []

    def _make(llm=None):
        ctx = CommandContext(now=lambda: datetime(2026, 11, 19, 14, 35))
        registry = CommandRegistry([*discover_builtin(), Talk], entry_points=False)
        clock = Clock()
        router = CommandRouter(ctx=ctx, llm=llm, registry=registry, clock=clock)
        made.append(router)
        return router, clock

    yield _make
    for router in made:
        router.registry.shutdown()


def _timers(router):
    return router.registry.get("timer").timers.active


# ------------------------------------------------------------------ cues


@pytest.mark.parametrize(
    "said, cue",
    [
        ("metti un taimer di cinque minuti", "timer*"),
        ("metti un temer di 5 minuti", "timer*"),
        ("imposta un tai mer di venti minuti", "timer*"),
        ("avvia la registrazione", "registra*"),
        ("che ore sono a tokyo", "che ore"),
    ],
)
def test_cue_matches(said, cue):
    assert cue_matches(normalize(said), cue)


def test_cue_does_not_match_unrelated_or_short_words():
    assert not cue_matches("che bella giornata", "timer*")
    assert not cue_matches("sono stato a roma", "radio")
    assert not cue_matches("il mio orario", "che ora")  # multi-word cues are never by sound
    assert not cue_matches("metti un taimer", "timer*", by_sound=False)


def test_cued_command_prefers_exact_and_honours_exclude(make):
    router, _ = make()
    reg = router.registry
    assert reg.cued_command("metti un taimer di cinque minuti") == "timer"
    assert reg.cued_command("metti un taimer", exclude={"timer"}) is None
    assert reg.cued_command("raccontami di quel libro") is None


# ---------------------------------------------------- cues mid-conversation


def test_cued_misheard_command_runs_mid_conversation(make):
    router, _ = make(FakeLLM("timer.set", {"minutes": 5}))
    router.handle("facciamo due chiacchiere")
    res = router.handle("metti un taimer di cinque minuti")
    assert res.source == "llm" and res.intent == "timer.set"
    assert res.reply == "Timer di 5 minuti avviato."
    assert router.ctx.floor == "talk"  # the conversation goes on
    talk = router.registry.get("talk")
    assert talk.heard == [] and talk.asides == [("metti un taimer di cinque minuti", "timer.set")]


def test_no_cue_mid_conversation_skips_the_model(make):
    llm = FakeLLM("timer.set", {"minutes": 5})
    router, _ = make(llm)
    router.handle("facciamo due chiacchiere")
    res = router.handle("raccontami qualcosa sui gatti")
    assert res.source == "floor" and llm.calls == []


def test_cue_but_model_says_unknown_goes_to_conversation(make):
    router, _ = make(FakeLLM("unknown"))
    router.handle("facciamo due chiacchiere")
    res = router.handle("mi piace ascoltare la radio la mattina")
    assert res.source == "floor" and res.reply == "Interessante."


# ------------------------------------------------------------ questions


def test_missing_duration_is_asked_and_the_answer_completes_it(make):
    router, _ = make(FakeLLM("timer.set", {}))
    res = router.handle("fammi partire il conto alla rovescia")
    assert res.source == "ask" and res.reply == "Per quanto tempo?"
    assert router.awaiting_answer() and _timers(router) == 0
    res = router.handle("cinque minuti")
    assert res.source == "answer" and res.intent == "timer.set"
    assert res.reply == "Timer di 5 minuti avviato."
    assert not router.awaiting_answer()


def test_question_in_english(make):
    router, _ = make(FakeLLM("timer.set", {}))
    router.ctx.lang = "en"
    assert router.handle("start a countdown please").reply == "For how long?"


def test_duration_taken_from_the_words_without_asking(make):
    llm = FakeLLM("timer.set", {})
    router, _ = make(llm)
    res = router.handle("tra dieci minuti dimmi di spegnere il forno")
    assert res.reply == "Timer di 10 minuti avviato."
    assert not router.awaiting_answer()


def test_never_mind_drops_only_the_question(make):
    router, _ = make(FakeLLM("timer.set", {}))
    router.handle("fammi partire il conto alla rovescia")
    res = router.handle("lascia perdere")
    assert res.source == "answer" and res.reply == "Va bene, lascio stare."
    assert _timers(router) == 0 and not router.awaiting_answer()


def test_a_command_of_its_own_replaces_the_question(make):
    router, _ = make(FakeLLM("timer.set", {}))
    router.handle("fammi partire il conto alla rovescia")
    res = router.handle("che ora è")
    assert res.intent == "time.now" and res.reply == "Sono le 14 e 35."
    assert not router.awaiting_answer()


def test_a_non_answer_is_routed_and_drops_the_question(make):
    llm = FakeLLM("timer.set", {})
    router, _ = make(llm)
    router.handle("fammi partire il conto alla rovescia")
    llm.intent = "unknown"
    res = router.handle("boh vediamo")
    assert res.source != "answer" and not router.awaiting_answer()


def test_question_expires(make):
    router, clock = make(FakeLLM("timer.set", {}))
    router.handle("fammi partire il conto alla rovescia")
    clock.t += 31
    assert not router.awaiting_answer()
    router.llm.intent = "unknown"
    assert router.handle("boh").source != "answer"


def test_question_mid_conversation_keeps_the_floor(make):
    router, _ = make(FakeLLM("timer.set", {}))
    router.handle("facciamo due chiacchiere")
    assert router.handle("metti un taimer").reply == "Per quanto tempo?"
    res = router.handle("tre minuti")
    assert res.source == "answer" and res.reply == "Timer di 3 minuti avviato."
    assert router.ctx.floor == "talk"


# ------------------------------------------------------------ intent API


def test_needs_must_be_slots():
    with pytest.raises(ValueError):
        intent("x.y", "d", slots={"n": SLOT_INT}, needs=("m",))
    with pytest.raises(ValueError):
        intent("x.y", "d", slots={"n": SLOT_INT}, ask=("Quanti?", "How many?"))
