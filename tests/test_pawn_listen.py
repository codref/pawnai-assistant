"""Pawn listen mode: "ti racconto una cosa" parks speech, then "È tutto?"."""

from __future__ import annotations

from datetime import datetime

import pytest

from pawn_assistant.commands import CommandContext, CommandRouter
from pawn_assistant.commands.builtin.pawn import CHAT_WIDGET, PawnCommand
from pawn_assistant.commands.registry import CommandRegistry

from test_pawn_plugin import Clock, FakeClient, _alerts


@pytest.fixture
def env():
    ctx = CommandContext(now=lambda: datetime(2026, 12, 14, 20, 0))
    reg = CommandRegistry(
        config={"pawn": {"server_url": "http://x", "listen_pause_s": 3}},
        entry_points=False,
    )
    router = CommandRouter(ctx=ctx, registry=reg)
    pawn = reg.get("pawn")
    assert isinstance(pawn, PawnCommand)
    pawn.client = FakeClient("Capito.")
    pawn.clock = Clock()
    pawn.cue = lambda: None
    pawn.schedule = lambda delay, fn: None
    pawn.spawn = lambda fn: fn()
    yield ctx, router, pawn
    reg.shutdown()


def _start(router, ctx, pawn):
    res = router.handle("ti racconto una cosa")
    assert res.intent == "pawn.listen" and res.reply == "Ti ascolto."
    assert ctx.floor == "pawn" and pawn.parking(ctx)
    assert ctx.floor_listen_ms == 3000.0  # the pause before "È tutto?"


def test_parks_then_asks_then_sends_everything_as_one_turn(env):
    ctx, router, pawn = env
    _start(router, ctx, pawn)
    assert pawn.on_parked("Facciamo un gioco.", ctx) is None
    assert pawn.on_parked("Simuliamo un breach di sicurezza.", ctx) is None
    assert pawn.client.calls == []  # nothing sent while parking
    draft = ctx.ui.data(CHAT_WIDGET)["turns"][-1]
    assert draft["who"] == "you" and draft["draft"] and "breach" in draft["text"]

    pawn.on_floor_timeout(ctx)  # the pause
    assert _alerts(ctx) == ["È tutto?"]
    assert not pawn.parking(ctx) and ctx.floor == "pawn"
    assert ctx.floor_listen_ms == 10000.0  # time to answer

    res = router.handle("sì")
    assert res.intent == "pawn.listen" and res.reply == "Capito."
    assert [c["message"] for c in pawn.client.calls] == [
        "Facciamo un gioco. Simuliamo un breach di sicurezza."
    ]
    assert pawn.listen_state == "" and pawn.listen_buf == []


def test_no_keeps_listening(env):
    ctx, router, pawn = env
    _start(router, ctx, pawn)
    pawn.on_parked("Prima parte.", ctx)
    pawn.on_floor_timeout(ctx)
    _alerts(ctx)
    res = router.handle("no aspetta")
    assert res.reply == "Ok, continua." and pawn.parking(ctx)
    pawn.on_parked("Seconda parte.", ctx)
    pawn.on_floor_timeout(ctx)
    router.handle("è tutto")
    assert pawn.client.calls[-1]["message"] == "Prima parte. Seconda parte."


def test_carrying_on_after_the_question_is_more_content(env):
    ctx, router, pawn = env
    _start(router, ctx, pawn)
    pawn.on_parked("Prima parte.", ctx)
    pawn.on_floor_timeout(ctx)
    res = router.handle("e poi c'è anche la questione del firewall che non risponde")
    assert res.reply == "" and pawn.parking(ctx)  # silent: back to listening
    assert pawn.client.calls == []
    assert len(pawn.listen_buf) == 2


def test_done_phrase_releases_buffer_without_intent_matching(env):
    ctx, router, pawn = env
    _start(router, ctx, pawn)
    # "ho finito" and "timer" mid-text must not end the chat or set a timer.
    pawn.on_parked("Quando ho finito il deploy ho messo un timer di cinque minuti.", ctx)
    release = pawn.on_parked("Ecco, è tutto.", ctx)
    assert release == "Quando ho finito il deploy ho messo un timer di cinque minuti."
    # Speech already in flight joins the release.
    release = pawn.on_parked("Ah, e il server era giù.", ctx)
    assert release.endswith("Ah, e il server era giù.")
    res = router.handle_floor(release)
    assert res.source == "floor" and res.reply == "Capito."
    assert pawn.client.calls[-1]["message"] == release
    assert ctx.floor == "pawn" and pawn.listen_state == "" and not pawn.listen_out


def test_drop_while_parking(env):
    ctx, router, pawn = env
    _start(router, ctx, pawn)
    pawn.on_parked("Una cosa che non serve.", ctx)
    assert pawn.on_parked("Lascia perdere.", ctx) is None
    assert _alerts(ctx) == ["Ok, lascio perdere."]
    assert pawn.listen_state == "" and pawn.listen_buf == [] and ctx.floor == "pawn"
    assert pawn.client.calls == []


def test_drop_after_the_question(env):
    ctx, router, pawn = env
    _start(router, ctx, pawn)
    pawn.on_parked("Bozza.", ctx)
    pawn.on_floor_timeout(ctx)
    res = router.handle("lascia perdere")
    assert res.intent == "pawn.listen" and res.reply == "Ok, lascio perdere."
    assert pawn.client.calls == [] and ctx.floor == "pawn"


def test_silence_right_after_start_is_a_plain_conversation(env):
    ctx, router, pawn = env
    _start(router, ctx, pawn)
    pawn.on_floor_timeout(ctx)  # nothing said: no question, usual pause
    assert _alerts(ctx) == [] and pawn.listen_state == "" and pawn.phase == "warm"


def test_no_answer_to_the_question_sends_it(env):
    ctx, router, pawn = env
    _start(router, ctx, pawn)
    pawn.on_parked("Tienilo da parte.", ctx)
    pawn.on_floor_timeout(ctx)  # → "È tutto?"
    assert _alerts(ctx) == ["È tutto?"]
    pawn.on_floor_timeout(ctx)  # nobody answers
    assert pawn.client.calls[-1]["message"] == "Tienilo da parte."
    assert _alerts(ctx) == ["Capito."]  # pawn's reply, said
    assert pawn.listen_state == "" and ctx.floor == "pawn"
    assert ctx.floor_listen_ms == 45000.0  # a plain conversation again


def test_question_never_outlives_its_window(env):
    """Session 2026-12-14: after an unanswered "È tutto?", "che ore sono" got "È tutto?"."""
    ctx, router, pawn = env
    _start(router, ctx, pawn)
    pawn.on_parked("Qualcosa.", ctx)
    pawn.on_floor_timeout(ctx)
    pawn.on_floor_timeout(ctx)
    _alerts(ctx)
    res = router.handle("che ore sono")
    assert res.intent == "time.now"
    assert _alerts(ctx) == []


def test_local_command_while_asking_runs_and_question_stands(env):
    ctx, router, pawn = env
    _start(router, ctx, pawn)
    pawn.on_parked("Qualcosa.", ctx)
    pawn.on_floor_timeout(ctx)
    res = router.handle("che ore sono")
    assert res.intent == "time.now"
    assert pawn.listen_state == "asking" and pawn.listen_buf == ["Qualcosa."]


def test_start_phrase_inside_a_long_sentence_is_a_normal_turn(env):
    """Session 2026-12-14: "…ascoltami un pochettino, quindi voglio capire…" started listen mode."""
    ctx, router, pawn = env
    text = "volevo fare una conversazione, ascoltami un pochettino, quindi voglio capire quale modello TTS"
    res = router.handle(text)
    assert res.intent != "pawn.listen" and pawn.listen_state == ""


def test_intent_model_pick_of_listen_on_a_long_sentence_is_a_turn(env):
    ctx, router, pawn = env
    ctx.utterance = "volevo fare una conversazione ascoltami un pochettino voglio capire quale modello tts"
    ctx.norm = ctx.utterance
    reply = pawn.listen({}, ctx)
    assert reply == "Capito." and pawn.listen_state == ""
    assert pawn.client.calls[-1]["message"] == ctx.utterance


def test_yes_with_more_words_sends_and_keeps_them(env):
    ctx, router, pawn = env
    _start(router, ctx, pawn)
    pawn.on_parked("Il TTS parla due lingue insieme.", ctx)
    pawn.on_floor_timeout(ctx)
    res = router.handle("sì, dimmi cosa ne pensi")
    assert res.intent == "pawn.listen" and res.reply == "Capito."
    assert pawn.client.calls[-1]["message"] == "Il TTS parla due lingue insieme. dimmi cosa ne pensi"


def test_no_with_more_words_is_more_content(env):
    ctx, router, pawn = env
    _start(router, ctx, pawn)
    pawn.on_parked("Prima.", ctx)
    pawn.on_floor_timeout(ctx)
    res = router.handle("no aspetta, c'è anche il problema delle prestazioni")
    assert res.reply == "" and pawn.parking(ctx)
    assert pawn.listen_buf[-1].endswith("problema delle prestazioni")
    assert pawn.client.calls == []


def test_english_flow(env):
    ctx, router, pawn = env
    ctx.lang = "en"
    assert router.handle("let me tell you something").intent == "pawn.listen"
    pawn.on_parked("We had an outage.", ctx)
    assert pawn.on_parked("That's all.", ctx) == "We had an outage."


def test_yes_outside_listen_mode_is_just_conversation(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    res = router.handle("sì")
    assert res.source == "floor"  # an ordinary turn, not pawn.listen
    assert pawn.client.calls[-1]["message"] == "sì"


def test_end_clears_listen_mode(env):
    ctx, router, pawn = env
    _start(router, ctx, pawn)
    pawn.on_parked("Qualcosa.", ctx)
    router.handle("fine conversazione")
    assert ctx.floor is None and pawn.listen_state == "" and pawn.listen_buf == []
    assert not pawn.parking(ctx)
