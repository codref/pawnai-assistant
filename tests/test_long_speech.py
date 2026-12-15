"""Long speech is content, never a command (draft/04-long-speech.md).

Scenarios replay the transcripts of the 2026-12-14 sessions; the guard test
runs every plugin's own phrases inside long sentences.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from pawn_assistant.commands import CommandContext, CommandRouter
from pawn_assistant.commands.base import UNKNOWN
from pawn_assistant.commands.builtin.pawn import PawnCommand
from pawn_assistant.commands.registry import CommandRegistry

from test_pawn_plugin import Clock, FakeClient, _alerts
from test_router import FakeLLM


def _make(chain=("pawn",), llm=None):
    ctx = CommandContext(now=lambda: datetime(2026, 12, 14, 20, 48))
    reg = CommandRegistry(
        config={"pawn": {"server_url": "http://x", "listen_pause_s": 3}},
        entry_points=False,
    )
    router = CommandRouter(ctx=ctx, registry=reg, chain=chain, llm=llm)
    pawn = reg.get("pawn")
    assert isinstance(pawn, PawnCommand)
    pawn.client = FakeClient("Capito.")
    pawn.clock = Clock()
    pawn.cue = lambda: None
    pawn.schedule = lambda delay, fn: None
    pawn.spawn = lambda fn: fn()
    return ctx, router, pawn


@pytest.fixture
def env():
    llm = FakeLLM("timer.set", {"minutes": 5})  # would grab anything it is shown
    ctx, router, pawn = _make(llm=llm)
    yield ctx, router, pawn, llm
    router.registry.shutdown()


def _sent(pawn):
    return [c["message"] for c in pawn.client.calls]


# 20:48 — 40 s captured fine, then classified as pawn.start and thrown away.
MONOLOGUE = (
    "Facciamo una conversazione, vorrei capire che cosa fare in caso di incidenti "
    "di cyber security, quali sono i passi da seguire e chi bisogna avvisare per primo."
)


def test_opener_monologue_reaches_pawn_whole(env):
    ctx, router, pawn, llm = env
    res = router.handle(MONOLOGUE)
    assert res.intent == "pawn.start" and res.rule == "opener+content"
    assert res.reply == "Capito."  # pawn's answer, not "Dimmi."
    assert _sent(pawn) == [MONOLOGUE]
    assert ctx.floor == "pawn" and llm.calls == []


def test_long_sentence_mentioning_a_timer_is_not_a_timer(env):
    ctx, router, pawn, llm = env
    text = "ho messo un timer di cinque minuti ma poi il server si è fermato e non so se è partito"
    res = router.handle(text)
    assert res.intent == "pawn.converse" and res.rule == "long-content"
    assert _sent(pawn) == [text] and llm.calls == []


# 20:28 — "ascoltami" inside the sentence switched on listen mode.
def test_listen_word_inside_a_long_sentence_is_not_listen_mode(env):
    ctx, router, pawn, llm = env
    text = (
        "volevo fare una conversazione, ascoltami un pochettino, quindi stiamo parlando "
        "di sicurezza informatica e vorrei capire meglio"
    )
    res = router.handle(text)
    assert res.intent == "pawn.start" and res.reply == "Capito."
    assert _sent(pawn) == [text]
    assert not pawn.listen_state


def test_mid_conversation_long_speech_never_ends_or_commands(env):
    ctx, router, pawn, llm = env
    router.handle("parliamo")
    assert ctx.floor == "pawn"
    for text in (
        "quando ho finito la riunione di oggi ti racconto cosa è successo con il cliente",
        "ho chiuso la conversazione con mio fratello e poi ho messo un timer per la pasta",
        "poi ti racconto una cosa che però riguarda il timer che avevo messo stamattina presto",
    ):
        res = router.handle(text)
        assert res.source == "floor" and res.rule == "long-content", text
        assert ctx.floor == "pawn"
    assert len(_sent(pawn)) == 3 and llm.calls == []
    # Short commands still work inside the conversation.
    assert router.handle("fine conversazione").intent == "pawn.end"
    assert ctx.floor is None


def test_short_command_still_a_command(env):
    ctx, router, pawn, llm = env
    res = router.handle("metti un timer di cinque minuti")
    assert res.intent == "timer.set" and res.rule == "short-command"
    assert _sent(pawn) == []


def test_long_dictated_note_is_still_a_note(env):
    ctx, router, pawn, llm = env
    pawn.client.drop = lambda text, **kw: {"speak": "Annotato."}
    res = router.handle("nota: comprare il latte, chiamare il dentista e ricordarsi di pagare la bolletta della luce")
    assert res.intent == "note.drop" and res.rule == "raw"


def test_listen_opener_parks_the_rest_then_sends_everything(env):
    ctx, router, pawn, llm = env
    first = "Ti racconto una cosa, ieri sono andato in ufficio e il server era di nuovo spento."
    res = router.handle(first)
    assert res.intent == "pawn.listen" and res.rule == "opener+content"
    assert res.reply == "Ti ascolto." and pawn.parking(ctx)
    assert pawn.on_parked("E il backup non era partito.", ctx) is None
    pawn.on_floor_timeout(ctx)
    assert _alerts(ctx) == ["È tutto?"]
    # A long answer to the question: judged on how it starts.
    res = router.handle("sì e dimmi cosa ne pensi di tutta questa storia del server e del backup")
    assert res.reply == "Capito."
    assert _sent(pawn) == [
        first + " E il backup non era partito. e dimmi cosa ne pensi di tutta questa storia del server e del backup"
    ]
    assert not pawn.listen_state
    # The question is over: a plain question is a plain command again.
    assert router.handle("che ore sono").intent != "pawn.listen"


def test_long_carry_on_after_the_question_is_more_content(env):
    ctx, router, pawn, llm = env
    router.handle("ti racconto una cosa")
    pawn.on_parked("Prima parte del racconto.", ctx)
    pawn.on_floor_timeout(ctx)
    _alerts(ctx)
    res = router.handle("e poi è successo anche che il collega ha riavviato tutto senza dire niente")
    assert res.reply == "" and pawn.parking(ctx)
    assert _sent(pawn) == []


def test_long_utterance_drops_an_open_question(env):
    ctx, router, pawn, llm = env
    llm.slots = {}
    assert router.handle("metti un timer").reply == "Per quanto tempo?"
    res = router.handle("in realtà volevo chiederti un'altra cosa sul server che si è fermato stanotte")
    assert res.rule == "long-content" and not router.awaiting_answer()


def test_limit_zero_turns_the_gate_off():
    ctx, router, pawn = _make(chain=())
    router.command_max_words = 0
    res = router.handle("ho messo un timer di cinque minuti ma poi il server si è fermato e non so")
    assert res.intent == "timer.set"
    router.registry.shutdown()


# ------------------------------------------------------------------ guard


def _phrases(router):
    for spec in router.registry.intents():
        if spec.name in (UNKNOWN, "greeting"):
            continue
        for example in spec.examples:
            yield spec.name, example


def test_no_plugin_phrase_runs_from_inside_a_long_sentence():
    """Every intent's own phrase, buried in a long sentence, is content."""
    ctx, router, pawn = _make(chain=(), llm=FakeLLM("timer.set", {"minutes": 1}))
    grabbed = []
    for name, example in _phrases(router):
        text = f"ieri sera mentre parlavo con mio fratello {example} e poi abbiamo cambiato discorso"
        res = router.handle(text)
        if res.intent != UNKNOWN or res.rule != "long-content":
            grabbed.append((name, text, res.intent, res.rule))
        ctx.floor = None
    assert grabbed == []
    assert router.llm.calls == []
    router.registry.shutdown()


def test_only_openers_run_from_the_start_of_a_long_sentence():
    ctx, router, pawn = _make(chain=(), llm=FakeLLM("timer.set", {"minutes": 1}))
    for name, example in _phrases(router):
        text = f"{example} e poi volevo dirti anche che ieri sera con mio fratello abbiamo cambiato discorso"
        res = router.handle(text)
        assert res.rule in ("long-content", "opener+content", "raw"), (name, text, res.intent, res.rule)
        if res.rule == "opener+content":
            assert res.slots.get("content") == text
        pawn._end(ctx)
    assert router.llm.calls == []
    router.registry.shutdown()
