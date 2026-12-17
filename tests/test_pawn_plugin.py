"""Pawn agent plugin: conversation floor, keypad unlock, relock, SSE client."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from pawn_assistant.commands import CommandContext, CommandRouter
from pawn_assistant.commands.builtin.pawn import CHAT_WIDGET, KEYPAD_WIDGET, PawnCommand, readback
from pawn_assistant.commands.builtin.pawn.client import PawnError, VoiceAnswer, iter_sse
from pawn_assistant.commands.registry import CommandRegistry
from pawn_assistant.pipeline.loop import State, WakeLoop


class FakeClient:
    configured = True

    def __init__(self, reply: str = "Ciao, eccomi.", fail: bool = False) -> None:
        self.reply, self.fail = reply, fail
        self.controls: list[str] = []
        self.calls: list[dict[str, Any]] = []
        self.display: str | None = None

    def voice(self, conversation, message, *, access="chat", lang="it", on_progress=None, **extra):
        self.calls.append({"conversation": conversation, "message": message, "access": access, **extra})
        if on_progress:
            on_progress("Using skill sessions…")
        if self.fail:
            raise PawnError("unreachable")
        return VoiceAnswer(self.reply, access=access, controls=list(self.controls), display=self.display)

    def session(self, device_id, *, lang="it", new=False):  # unregistered in these tests
        raise AssertionError("no device id: the session endpoint must not be called")


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def env():
    ctx = CommandContext(now=lambda: datetime(2026, 11, 20, 20, 0))
    reg = CommandRegistry(
        config={"pawn": {"server_url": "http://x", "unlock_code": "4321"}},
        entry_points=False,
    )
    router = CommandRouter(ctx=ctx, registry=reg)
    pawn = reg.get("pawn")
    assert isinstance(pawn, PawnCommand)
    pawn.client = FakeClient()
    pawn.clock = Clock()
    pawn.cue = lambda: None
    pawn.scheduled = []
    pawn.schedule = lambda delay, fn: pawn.scheduled.append((delay, fn))
    yield ctx, router, pawn
    reg.shutdown()


def _alerts(ctx: CommandContext) -> list[str]:
    out = []
    while not ctx.alerts.empty():
        out.append(ctx.alerts.get_nowait().text)
    return out


def test_start_takes_floor_and_routes_free_text(env):
    ctx, router, pawn = env
    res = router.handle("Pawn, iniziamo una conversazione")
    assert res.intent == "pawn.start" and res.reply == "Dimmi."
    assert ctx.floor == "pawn" and ctx.ui.is_open(CHAT_WIDGET)
    assert ctx.floor_listen_ms == 45000.0  # hot window: a conversation, not a command

    # Would normally be the clock intent — inside a conversation it goes to pawn.
    res = router.handle("che ore sono secondo te in Giappone")
    assert res.source == "floor" and res.reply == "Ciao, eccomi."
    call = pawn.client.calls[-1]
    assert call["access"] == "chat" and call["conversation"].startswith("voice:")
    turns = ctx.ui.data(CHAT_WIDGET)["turns"]
    assert [t["who"] for t in turns] == ["you", "pawn"]

    res = router.handle("fine conversazione")
    assert res.intent == "pawn.end" and ctx.floor is None
    assert not ctx.ui.is_open(CHAT_WIDGET)


def test_english_start_phrase(env):
    ctx, router, _ = env
    assert router.handle("let's start a conversation").intent == "pawn.start"


def test_exact_stop_ends_conversation(env):
    ctx, router, _ = env
    router.handle("parliamo")
    res = router.handle("stop")
    assert res.intent == "pawn.end" and ctx.floor is None
    assert res.reply == "Ok, a dopo."


def test_server_error_keeps_floor(env):
    ctx, router, pawn = env
    pawn.client.fail = True
    router.handle("parliamo")
    res = router.handle("come va")
    assert res.reply == "Pawn non risponde." and ctx.floor == "pawn"


def test_unlock_wrong_then_right_code(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    res = router.handle("sblocca le sessioni")
    assert res.intent == "pawn.unlock" and ctx.ui.is_open(KEYPAD_WIDGET)
    assert "4321" not in str(ctx.ui.snapshot())  # code never reaches the HUD

    pawn.on_ui_action(KEYPAD_WIDGET, "submit", {"code": "0000"})
    assert ctx.ui.data(KEYPAD_WIDGET)["result"] == "wrong"
    assert _alerts(ctx) == ["Codice errato."]
    router.handle("dimmi le sessioni di ieri")
    assert pawn.client.calls[-1]["access"] == "chat"

    pawn.on_ui_action(KEYPAD_WIDGET, "submit", {"code": "4321"})
    assert not ctx.ui.is_open(KEYPAD_WIDGET)
    assert _alerts(ctx) == ["Accesso completo."]
    assert ctx.ui.data(CHAT_WIDGET)["access"] == "full"
    router.handle("dimmi le sessioni di ieri")
    assert pawn.client.calls[-1]["access"] == "full"

    res = router.handle("blocca")
    assert res.intent == "pawn.lock"
    router.handle("e adesso?")
    assert pawn.client.calls[-1]["access"] == "chat"


def test_unlock_outside_conversation_starts_one(env):
    ctx, router, _ = env
    res = router.handle("unlock the sessions skills")
    assert res.intent == "pawn.unlock"
    assert ctx.floor == "pawn" and ctx.ui.is_open(KEYPAD_WIDGET)


def test_unlock_is_timed_not_tied_to_the_conversation(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    router.handle("sblocca le sessioni")
    pawn.on_ui_action(KEYPAD_WIDGET, "submit", {"code": "4321"})
    router.handle("fine conversazione")  # ending the conversation keeps the unlock
    router.handle("parliamo")
    router.handle("ciao")
    assert pawn.client.calls[-1]["access"] == "full"

    pawn.clock.t += 15 * 60 + 1  # …until its window runs out
    router.handle("ciao")
    assert pawn.client.calls[-1]["access"] == "chat"


def test_lockout_after_three_failures(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    router.handle("sblocca le sessioni")
    for _ in range(3):
        pawn.on_ui_action(KEYPAD_WIDGET, "submit", {"code": "1"})
    assert not ctx.ui.is_open(KEYPAD_WIDGET)
    res = router.handle("sblocca le sessioni")
    assert "riprova" in res.reply.lower() and not ctx.ui.is_open(KEYPAD_WIDGET)
    pawn.clock.t += 61
    router.handle("sblocca le sessioni")
    pawn.on_ui_action(KEYPAD_WIDGET, "submit", {"code": "4321"})
    assert pawn.access == "full"


def test_floor_timeout_pauses_then_the_wake_word_continues(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    router.handle("mi chiamo Davide")
    key = pawn.conversation
    pawn.on_floor_timeout(ctx)  # hot window over: warm, quietly
    assert ctx.floor == "pawn" and pawn.phase == "warm" and _alerts(ctx) == []
    assert ctx.ui.data(CHAT_WIDGET)["phase"] == "warm"
    assert ctx.ui.data(CHAT_WIDGET)["paused_until_s"] == 600
    assert [d for d, _ in pawn.scheduled] == [600.5]

    pawn.clock.t += 5 * 60
    res = router.handle("come mi chiamo?")  # after the wake word: same conversation
    assert res.source == "floor" and pawn.phase == "hot"
    assert pawn.client.calls[-1]["conversation"] == key
    assert [t["text"] for t in ctx.ui.data(CHAT_WIDGET)["turns"]][0] == "mi chiamo Davide"


def test_warm_conversation_ends_quietly_after_the_idle_window(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    router.handle("ciao")
    key = pawn.conversation
    pawn.on_floor_timeout(ctx)
    pawn.clock.t += 10 * 60 + 1
    pawn.scheduled[-1][1]()  # the timer fires
    assert ctx.floor is None and not pawn.in_conversation and not ctx.ui.is_open(CHAT_WIDGET)
    assert _alerts(ctx) == [] and pawn.conversation == key  # the topic stays
    assert router.handle("parliamo").reply == "Riprendiamo. Dimmi."


def test_stale_warm_timer_does_nothing_after_a_new_turn(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    pawn.on_floor_timeout(ctx)
    stale = pawn.scheduled[-1][1]
    router.handle("ciao")  # back to hot
    pawn.clock.t += 10 * 60 + 1
    stale()
    assert ctx.floor == "pawn" and pawn.phase == "hot"


def test_router_ends_a_lapsed_warm_conversation_before_routing(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    pawn.on_floor_timeout(ctx)
    pawn.clock.t += 10 * 60 + 1
    res = router.handle("che ore sono")
    assert res.intent == "time.now" and ctx.floor is None


def test_no_warm_window_ends_on_timeout(env):
    ctx, router, pawn = env
    pawn.config["conversation_idle_minutes"] = 0
    router.handle("parliamo")
    router.handle("sblocca le sessioni")
    pawn.on_floor_timeout(ctx)
    assert ctx.floor == "pawn"  # paused while the code is being typed
    ctx.ui.close(KEYPAD_WIDGET)
    pawn.on_floor_timeout(ctx)
    assert ctx.floor is None and _alerts(ctx)[-1] == "Ok, a dopo."


def test_old_followup_timeout_key_still_sets_the_hot_window(env):
    ctx, router, pawn = env
    pawn.config["followup_timeout_s"] = 20
    router.handle("parliamo")
    assert ctx.floor_listen_ms == 20000.0
    pawn.config["listen_s"] = 60
    router.handle("ciao")
    assert ctx.floor_listen_ms == 20000.0  # set when the floor opens
    router.handle("fine conversazione")
    router.handle("parliamo")
    assert ctx.floor_listen_ms == 60000.0


def test_disable_releases_floor(env):
    ctx, router, _ = env
    router.handle("parliamo")
    router.registry.set_enabled("pawn", False)
    assert ctx.floor is None


def test_iter_sse_parses_events_and_skips_keepalive():
    raw = [
        b": keep-alive\n", b"\n",
        b"event: progress\n", b'data: {"kind": "skill", "text": "Using skill"}\n', b"\n",
        b"event: answer\n", b'data: {"content": "Ciao."}\n', b"\n",
        b"event: done\n", b'data: {"run_id": "r1"}\n', b"\n",
    ]
    assert [e for e, _ in iter_sse(iter(raw))] == ["progress", "answer", "done"]


# ------------------------------------------------------------------ loop


def _loop(router: CommandRouter) -> WakeLoop:
    loop = WakeLoop.__new__(WakeLoop)
    loop.router = router
    loop.ctx = router.ctx
    loop.events = []
    loop.calls = []
    loop._stop = type("E", (), {"is_set": staticmethod(lambda: False)})()
    loop._return_to_idle = lambda **k: loop.calls.append("idle")
    loop._follow_up_listen = lambda: loop.calls.append("followup")
    return loop


def test_loop_reopens_mic_while_floor_held(env):
    ctx, router, _ = env
    loop = _loop(router)
    loop._after_turn()
    router.handle("parliamo")
    loop._after_turn()
    router.handle("fine conversazione")
    loop._after_turn()
    assert loop.calls == ["idle", "followup", "idle"]


def test_followup_timeout_asks_owner(env):
    ctx, router, pawn = env
    loop = _loop(router)
    router.handle("parliamo")
    loop._on_followup_timeout()
    assert loop.calls == ["idle"]  # mic closed…
    assert ctx.floor == "pawn" and pawn.phase == "warm"  # …conversation paused
    assert _alerts(ctx) == []


@pytest.mark.parametrize("text,noise", [
    ("", True), ("Mmm.", True), ("uh, hm", True), ("…", True),
    ("sì", False), ("ok", False), ("No.", False), ("e poi?", False),
])
def test_followup_noise(text, noise):
    from pawn_assistant.pipeline.loop import is_followup_noise

    assert is_followup_noise(text) is noise


@pytest.mark.parametrize("text", ["Thank you.", "thanks", "You", "Bye bye."])
def test_followup_stock_hallucinations_are_noise(text):
    from pawn_assistant.pipeline.loop import is_followup_noise

    assert is_followup_noise(text) is True


@pytest.mark.parametrize("text,mass,min_mass,reason", [
    ("Das ist so schön!", 0.12, 0.5, "foreign_language(mass=0.12)"),
    ("che ore sono", 0.93, 0.5, None),
    ("Das ist so schön!", 0.12, 0.0, None),  # off
    ("che ore sono", None, 0.5, None),  # remote ASR: not measured
    ("Mmm.", 0.99, 0.5, "noise_words"),
])
def test_followup_noise_reason(text, mass, min_mass, reason):
    from pawn_assistant.pipeline.asr import TranscriptResult
    from pawn_assistant.pipeline.loop import followup_noise_reason

    result = TranscriptResult(text, 1000.0, 100.0, "it", 0.9, allowed_mass=mass)
    assert followup_noise_reason(result, min_mass) == reason


def test_followup_turns_are_capped_without_the_wake_word(env):
    ctx, router, _ = env
    loop = _loop(router)
    loop.settings = type("S", (), {"max_followup_turns": 3})()
    loop._on_followup_timeout = lambda: loop.calls.append("timeout")
    router.handle("parliamo")
    for _ in range(4):
        loop._after_turn()
    assert loop.calls == ["followup", "followup", "followup", "timeout"]


def test_followup_cap_resets_on_idle(env):
    ctx, router, _ = env
    loop = _loop(router)
    loop.settings = type("S", (), {"max_followup_turns": 1})()
    loop._on_followup_timeout = lambda: loop.calls.append("timeout")
    router.handle("parliamo")
    loop._after_turn()
    assert loop._followup_turns == 1
    # The chain ends (timeout / wake word needed again): the real reset runs.
    loop._reset_turn = lambda **k: None
    loop._set_state = lambda st: None
    WakeLoop._return_to_idle(loop)
    assert loop._followup_turns == 0
    loop._after_turn()  # a fresh conversation gets its own turns
    assert loop.calls == ["followup", "followup"]


def test_noise_in_the_followup_keeps_listening_for_what_is_left(env):
    import time as _time

    ctx, router, _ = env
    loop = _loop(router)
    loop._follow_up_listen = lambda **k: loop.calls.append(("followup", round(k["wait_ms"], -3), k["beep"]))
    loop._on_followup_timeout = lambda: loop.calls.append("timeout")
    router.handle("parliamo")
    loop._followup_deadline = _time.monotonic() + 20.0
    loop._followup_noise = True
    loop._after_turn()
    assert loop.calls == [("followup", 20000.0, False)]
    loop._followup_deadline = _time.monotonic() + 0.5
    loop._followup_noise = True
    loop._after_turn()
    assert loop.calls[-1] == "timeout"


def test_floor_reply_spoken_verbatim_by_sentence(env):
    ctx, router, pawn = env
    pawn.client.reply = "Hai tre sessioni. Vuoi il riassunto?"
    router.handle("parliamo")
    loop = _loop(router)
    loop.tts = None
    loop.phraser = object()  # would explode if used
    loop._set_state = lambda s: setattr(loop, "_state", s)
    loop._emit_event = loop.events.append
    loop._state = State.IDLE
    loop._run_command("quante sessioni ho")
    replies = [e for e in loop.events if e.get("name") == "reply"]
    assert [(e["seq"], e["text"]) for e in replies] == [
        (0, "Hai tre sessioni."),
        (1, "Hai tre sessioni. Vuoi il riassunto?"),
    ]


# ------------------------------------------------------------------ stop / lock phrasing

# Real transcripts from a test session that previously leaked to the agent.
@pytest.mark.parametrize(
    "text",
    [
        "Possiamo smettere di conversare.",
        "Fa ermati.",
        "Fermati.",
        "Basta così, grazie.",
        "Smettila di ascoltarmi.",
        "Ok, a dopo!",
        "Ciao ciao.",
        "Chiudi la conversazione per favore.",
        "Stop listening.",
        "End the conversation.",
    ],
)
def test_end_phrasings(env, text):
    ctx, router, _ = env
    router.handle("parliamo")
    res = router.handle(text)
    assert res.intent in ("pawn.end", "cancel"), (text, res.intent)
    assert ctx.floor is None


@pytest.mark.parametrize(
    "text",
    [
        "Bene, adesso puoi bloccare l'accesso, per favore.",
        "Blocca di nuovo le sessioni.",
        "Richiudi l'accesso.",
        "Revoca l'accesso completo.",
        "Blocca.",
        "Lock the sessions again.",
    ],
)
def test_lock_phrasings(env, text):
    ctx, router, pawn = env
    router.handle("parliamo")
    router.handle("sblocca le sessioni")
    pawn.on_ui_action(KEYPAD_WIDGET, "submit", {"code": "4321"})
    res = router.handle(text)
    assert res.intent == "pawn.lock", (text, res.intent)
    assert pawn.access == "chat" and ctx.floor == "pawn"


@pytest.mark.parametrize(
    "text",
    [
        "Raccontami una barzelletta.",
        "Chi è Warren? Cerca nelle sessioni.",
        "Di cosa parlava la sessione cve nginx di ieri?",
        "Come si ferma un attacco a nginx?",
        "Sblocca le sessioni.",
        "Ciao, come stai?",
    ],
)
def test_normal_turns_not_mistaken_for_control(env, text):
    ctx, router, _ = env
    router.handle("parliamo")
    res = router.handle(text)
    assert res.intent not in ("pawn.end", "pawn.lock", "cancel"), (text, res.intent)
    assert ctx.floor == "pawn"


def test_agent_end_control_releases_floor(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    pawn.client.controls = ["end"]
    res = router.handle("ok direi che per stasera abbiamo chiacchierato abbastanza")
    assert res.source == "floor" and ctx.floor is None
    assert not ctx.ui.is_open(CHAT_WIDGET)


def test_agent_lock_control_relocks(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    router.handle("sblocca le sessioni")
    pawn.on_ui_action(KEYPAD_WIDGET, "submit", {"code": "4321"})
    pawn.client.controls = ["lock"]
    router.handle("niente più dati riservati per oggi")
    assert pawn.access == "chat" and ctx.floor == "pawn"
    pawn.client.controls = []
    router.handle("e ora?")
    assert pawn.client.calls[-1]["access"] == "chat"


def test_conversation_model_is_sent_with_each_turn(env):
    _ctx, router, pawn = env
    router.handle("Pawn, iniziamo una conversazione")
    router.handle("come stai")
    assert "model" not in pawn.client.calls[-1]  # empty → the server picks
    pawn.config["model"] = "ollama@gemma4:26b"
    router.handle("e adesso?")
    assert pawn.client.calls[-1]["model"] == "ollama@gemma4:26b"


def test_client_puts_model_in_the_voice_payload(monkeypatch):
    import json
    import urllib.request

    from pawn_assistant.commands.builtin.pawn.client import PawnClient

    sent = []

    def fake_urlopen(req, timeout=None):
        sent.append(json.loads(req.data))
        raise OSError("stop here")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    client = PawnClient("http://pawn", token="t")
    for model in (None, "openrouter@z-ai/glm-5.3-flash"):
        with pytest.raises(PawnError):
            client.voice("voice:x", "ciao", model=model)
    assert "model" not in sent[0]
    assert sent[1]["model"] == "openrouter@z-ai/glm-5.3-flash"


# ------------------------------------------------------------------ rolling conversation (no device id)


def test_conversation_continues_across_wakes(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    router.handle("mi chiamo Davide")
    key = pawn.client.calls[-1]["conversation"]
    router.handle("fine conversazione")
    assert ctx.floor is None and not pawn.in_conversation

    res = router.handle("parliamo")
    assert res.reply == "Riprendiamo. Dimmi."
    router.handle("come mi chiamo?")
    assert pawn.client.calls[-1]["conversation"] == key
    turns = ctx.ui.data(CHAT_WIDGET)["turns"]
    assert [t["text"] for t in turns][:2] == ["mi chiamo Davide", "Ciao, eccomi."]


def test_unlock_survives_closing_the_chat_and_new_topic_locks(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    router.handle("sblocca le sessioni")
    pawn.on_ui_action(KEYPAD_WIDGET, "submit", {"code": "4321"})
    pawn.on_ui_action(CHAT_WIDGET, "close", {})
    router.handle("parliamo")
    router.handle("ciao")
    assert pawn.client.calls[-1]["access"] == "full"
    router.handle("nuova conversazione")
    router.handle("ciao")
    assert pawn.client.calls[-1]["access"] == "chat"


def test_unmatched_speech_after_the_end_keeps_topic_turns_and_unlock(env):
    ctx, router, pawn = env
    router.chain = ["pawn"]
    router.handle("parliamo")
    router.handle("sblocca le sessioni")
    pawn.on_ui_action(KEYPAD_WIDGET, "submit", {"code": "4321"})
    router.handle("riassumi l'ultima sessione")
    key = pawn.conversation
    router.handle("fine conversazione")
    res = router.handle("cosa ti ho chiesto?")  # the reply chain, not "parliamo"
    assert res.source == "pawn"
    assert pawn.client.calls[-1]["conversation"] == key
    assert pawn.client.calls[-1]["access"] == "full"
    texts = [t["text"] for t in ctx.ui.data(CHAT_WIDGET)["turns"]]
    assert "riassumi l'ultima sessione" in texts and texts[-2] == "cosa ti ho chiesto?"
    assert ctx.floor == "pawn" and pawn.phase == "hot"


def test_local_command_mid_conversation_keeps_the_floor(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    calls = len(pawn.client.calls)
    res = router.handle("che ore sono")
    assert res.intent == "time.now" and res.source == "fastpath"
    assert len(pawn.client.calls) == calls  # never sent to the agent
    assert ctx.floor == "pawn" and pawn.in_conversation
    turns = ctx.ui.data(CHAT_WIDGET)["turns"]
    assert turns[-2]["text"] == "che ore sono" and turns[-1]["source"] == "time.now"
    res = router.handle("che ore sono secondo te in Giappone")  # a question: the agent's
    assert res.source == "floor"


def test_chat_widget_shows_the_session(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    data = ctx.ui.data(CHAT_WIDGET)
    assert data["phase"] == "hot" and data["session"] == pawn.conversation[-6:]


def test_local_key_rolls_over_after_idle(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    router.handle("ciao")
    key = pawn.client.calls[-1]["conversation"]
    router.handle("fine conversazione")
    pawn.clock.t += 8 * 3600 + 1
    assert router.handle("parliamo").reply == "Dimmi."
    router.handle("ciao")
    assert pawn.client.calls[-1]["conversation"] != key
    assert len(ctx.ui.data(CHAT_WIDGET)["turns"]) == 2


@pytest.mark.parametrize("in_conversation", [True, False])
def test_new_conversation_resets_and_forgets(env, in_conversation):
    ctx, router, pawn = env
    router.handle("parliamo")
    router.handle("ciao")
    old = pawn.client.calls[-1]["conversation"]
    if not in_conversation:
        router.handle("fine conversazione")
    res = router.handle("nuova conversazione")
    assert res.intent == "pawn.new" and res.reply == "Ok, nuova conversazione."
    assert pawn.client.calls[-1] == {"conversation": old, "message": "/reset", "access": "chat"}
    assert ctx.floor == "pawn" and ctx.ui.data(CHAT_WIDGET)["turns"] == []
    router.handle("ciao")
    assert pawn.client.calls[-1]["conversation"] not in (old, None)


@pytest.mark.parametrize(
    "text",
    [
        "Nuova conversazione.",
        "Facciamo una nuova chiacchierata.",
        "Cambiamo argomento.",
        "Ricominciamo da capo.",
        "Dimentica tutto quello che ci siamo detti.",
        "New conversation, please.",
        "Start over.",
        "Change the subject.",
        "Forget everything.",
    ],
)
def test_new_phrasings(env, text):
    _ctx, router, _ = env
    router.handle("parliamo")
    assert router.handle(text).intent == "pawn.new", text


@pytest.mark.parametrize(
    "text",
    [
        "Forget about the meeting, what's next?",
        "Ho una nuova idea per la conversazione di ieri.",
        "Di che argomento parlavamo?",
    ],
)
def test_questions_not_mistaken_for_new(env, text):
    _ctx, router, _ = env
    router.handle("parliamo")
    assert router.handle(text).source == "floor", text


def test_client_session_payload_and_golden_reply(monkeypatch):
    import io
    import json
    import urllib.request
    from pathlib import Path

    from pawn_assistant.commands.builtin.pawn.client import PawnClient

    golden = (Path(__file__).parent / "contracts" / "voice" / "session.json").read_bytes()
    sent = []

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        sent.append((req.full_url, json.loads(req.data)))
        return Resp(golden)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    client = PawnClient("http://pawn", token="t")
    info = client.session("dev1", lang="en")
    client.session("dev1", new=True)
    assert sent[0] == ("http://pawn/v1/pawn/voice/session", {"device_id": "dev1", "lang": "en"})
    assert sent[1][1] == {"device_id": "dev1", "lang": "it", "new": True}
    assert info["conversation"].startswith("voice:") and info["resumed"] is True


# ------------------------------------------------------------------ screen text (display)


def test_screen_text_is_shown_under_the_reply(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    pawn.client.reply = "Hai tre sessioni. Il resto è sullo schermo."
    pawn.client.display = "- **Demo** con Sean\n- Standup"
    router.handle("che sessioni ho")
    last = ctx.ui.data(CHAT_WIDGET)["turns"][-1]
    assert last == {"who": "pawn", "text": "Hai tre sessioni. Il resto è sullo schermo.",
                    "display": "- **Demo** con Sean\n- Standup"}
    pawn.client.display = None
    router.handle("grazie")
    assert "display" not in ctx.ui.data(CHAT_WIDGET)["turns"][-1]


def test_read_it_all_speaks_the_screen_text(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    assert router.handle("leggimelo tutto").reply == "Non c'è altro da leggere."
    pawn.client.display = "## Sessioni\n- **Demo** con Sean\n\n| giorno | ore |\n|---|---|\n| lunedì | 2 |"
    router.handle("che sessioni ho")
    calls = len(pawn.client.calls)
    res = router.handle("Leggimelo tutto.")
    assert res.intent == "pawn.read"
    assert res.reply == "Sessioni. Demo con Sean. giorno, ore. lunedì, 2."
    assert len(pawn.client.calls) == calls and ctx.floor == "pawn"
    # Also right after the next wake, before saying "parliamo".
    router.handle("fine conversazione")
    assert router.handle("read it all").intent == "pawn.read"


@pytest.mark.parametrize("text", ["Leggimi le notizie.", "Read the book about cats."])
def test_reading_requests_still_go_to_the_agent(env, text):
    _ctx, router, pawn = env
    router.handle("parliamo")
    pawn.client.display = "- x"
    router.handle("dimmi")
    assert router.handle(text).source == "floor", text


# ── Rolling session, reply chain, breaker ─────────────────────────────────────


class SessionClient(FakeClient):
    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self.sessions: list[dict[str, Any]] = []
        self.key = "voice:dev:1"

    def session(self, device_id, *, lang="it", new=False):
        self.sessions.append({"device_id": device_id, "new": new})
        if new:
            self.key = "voice:dev:2"
        return {"conversation": self.key, "resumed": not new, "turns": 4 if not new else 0, "model": "groq@fast"}


def _chain_env(chain, local=None):
    ctx = CommandContext(now=lambda: datetime(2026, 11, 29, 9, 0))
    reg = CommandRegistry(
        config={"pawn": {"server_url": "http://x", "model": "groq@fast"}}, entry_points=False
    )
    router = CommandRouter(ctx=ctx, registry=reg, chain=chain, local_reply=local)
    pawn = reg.get("pawn")
    assert isinstance(pawn, PawnCommand)
    pawn.client = SessionClient()
    pawn.clock = Clock()
    pawn.cue = lambda: None
    pawn.schedule = lambda delay, fn: None
    pawn.device_id = "dev"
    return ctx, router, pawn, reg


def test_session_rolls_across_conversations_and_new_starts_over():
    ctx, router, pawn, reg = _chain_env(["pawn"])
    try:
        router.handle("parliamo")
        router.handle("come va?")
        assert pawn.client.calls[-1]["conversation"] == "voice:dev:1"
        assert pawn.client.calls[-1]["model"] == "groq@fast" and pawn.client.calls[-1]["device_id"] == "dev"
        router.handle("fine conversazione")
        assert ctx.floor is None and pawn.conversation == "voice:dev:1"
        router.handle("parliamo")  # next wake: the cached key, no new lookup
        assert len(pawn.client.sessions) == 1 and pawn.conversation == "voice:dev:1"
        pawn.clock.t += 8 * 3600 + 1  # idled out: ask the server again
        router.handle("fine conversazione")
        router.handle("parliamo")
        assert len(pawn.client.sessions) == 2
        res = router.handle("nuova conversazione")
        assert res.intent == "pawn.new" and "nuova" in res.reply.lower()
        assert pawn.client.sessions[-1]["new"] is True and pawn.conversation == "voice:dev:2"
    finally:
        reg.shutdown()


def test_server_end_control_keeps_the_session():
    ctx, router, pawn, reg = _chain_env(["pawn"])
    try:
        router.handle("parliamo")
        pawn.client.controls = ["end"]
        router.handle("ok grazie, basta così per oggi direi")
        assert ctx.floor is None and pawn.conversation == "voice:dev:1"
    finally:
        reg.shutdown()


def test_unmatched_phrase_goes_to_pawn_and_opens_the_floor():
    ctx, router, pawn, reg = _chain_env(["pawn", "local"], local=lambda t, l: "locale")
    try:
        res = router.handle("raccontami la storia di Genova")
        assert res.source == "pawn" and res.reply == "Ciao, eccomi."
        assert ctx.floor == "pawn"  # follow-ups need no wake word
    finally:
        reg.shutdown()


def test_local_commands_never_reach_the_server():
    ctx, router, pawn, reg = _chain_env(["pawn", "local"], local=lambda t, l: "locale")
    try:
        res = router.handle("che ore sono")
        assert res.intent == "time.now" and pawn.client.calls == []
    finally:
        reg.shutdown()


def test_unreachable_pawn_falls_to_local_and_trips_the_breaker():
    heard: list[str] = []
    ctx, router, pawn, reg = _chain_env(
        ["pawn", "local"], local=lambda t, l: heard.append(t) or "Genova è antica."
    )
    try:
        pawn.client.fail = True
        res = router.handle("raccontami la storia di Genova")
        assert res.source == "local" and res.reply == "Genova è antica."
        assert res.skipped == ["pawn: declined"] and ctx.floor is None
        assert "retrying" in (pawn.unavailable() or "")
        calls = len(pawn.client.calls)
        res = router.handle("e di Torino?")
        assert res.source == "local" and res.skipped[0].startswith("pawn: unreachable")
        assert len(pawn.client.calls) == calls  # skipped without a network call
        pawn.clock.t += 61
        assert pawn.unavailable() is None
    finally:
        reg.shutdown()


def test_local_first_answers_without_the_server():
    ctx, router, pawn, reg = _chain_env(["local", "pawn"], local=lambda t, l: "Risposta locale.")
    try:
        res = router.handle("raccontami la storia di Genova")
        assert res.source == "local" and pawn.client.calls == []
        none = _chain_env(["local", "pawn"], local=lambda t, l: None)
        try:
            assert none[1].handle("raccontami la storia di Genova").source == "pawn"
        finally:
            none[3].shutdown()
    finally:
        reg.shutdown()


def test_floor_holder_offline_hands_the_turn_to_local():
    ctx, router, pawn, reg = _chain_env(["pawn", "local"], local=lambda t, l: "offline ok")
    try:
        router.handle("parliamo")
        pawn.client.fail = True
        res = router.handle("dimmi qualcosa di bello")
        assert res.source == "local" and res.reply == "offline ok"
        assert res.skipped == ["pawn: unreachable"]
        turn = ctx.ui.data(CHAT_WIDGET)["turns"][-1]  # shown in the same chat, tagged
        assert turn == {"who": "pawn", "text": "offline ok", "source": "local"}
    finally:
        reg.shutdown()


def test_empty_chain_keeps_the_old_unknown_reply():
    ctx, router, pawn, reg = _chain_env([])
    try:
        assert router.handle("raccontami la storia di Genova").intent == "unknown"
    finally:
        reg.shutdown()


# --------------------------------------------------------------------- quick drops


class DropClient(FakeClient):
    def __init__(
        self, speak: str = "Annotato.", error: PawnError | None = None, reminders: bool = True
    ) -> None:
        super().__init__()
        self.speak, self.error, self.reminders = speak, error, reminders
        self.drops: list[dict[str, Any]] = []

    def drop(self, text, *, device_id=None, lang="it", when=None):
        row = {"text": text, "device_id": device_id, "lang": lang}
        if when is not None:
            row["when"] = when
        self.drops.append(row)
        if self.error is not None:
            raise self.error
        receipt = {"id": "d1", "duplicate": False}
        if when is not None and self.reminders:
            receipt["remind_at"] = "2026-12-17T17:30:00"
        return {"receipt": receipt, "speak": self.speak}


@pytest.mark.parametrize(
    "said,text",
    [
        ("nota: chiama Anna per il preventivo", "chiama Anna per il preventivo"),
        ("Nota, comprare il latte.", "comprare il latte."),
        ("drop: ask for three quotes", "ask for three quotes"),
        ("ok pawn, appunta: !task rivedere il budget", "!task rivedere il budget"),
        ("annota comprare il latte", "comprare il latte"),
        # What the ASR made of the verbs on 2026-12-17 (they went to the LLM).
        ("Segnati Windows Server duemilasedici.", "Windows Server duemilasedici."),
        ("Annotta di controllare le mail.", "controllare le mail."),
        ("segnamelo, il codice è 4521", "il codice è 4521"),
        # A time inside or a bare day up front is part of the note.
        ("nota: la riunione di domani è spostata", "la riunione di domani è spostata"),
        ("ok pawn appunta rivedere il budget", "rivedere il budget"),
        ("prendi nota che domani piove", "domani piove"),
        ("take a note that the meeting moved", "the meeting moved"),
        ("note down call the plumber", "call the plumber"),
    ],
)
def test_drop_posts_text_and_speaks_server_reply(env, said, text):
    ctx, router, pawn = env
    pawn.client = DropClient()
    pawn.device_id = "dev-1"
    res = router.handle(said)
    assert res.intent == "note.drop" and res.source == "fastpath"
    assert res.reply == f"Annotato: {readback(text)}."  # read back: you hear what was saved
    assert pawn.client.drops == [{"text": text, "device_id": "dev-1", "lang": "it"}]
    assert pawn.client.calls == []  # no voice turn
    assert ctx.floor is None and not pawn.in_conversation  # no conversation opened


@pytest.mark.parametrize(
    "said",
    ["note che cosa hai detto", "nota", "prendi nota di questo", "segna questo punto si chiama orto"],
)
def test_no_drop_without_colon_or_comma(env, said):
    _, router, pawn = env
    pawn.client = DropClient()
    assert router.classify(said).intent != "note.drop"


def test_drop_inside_conversation_keeps_the_floor_and_skips_the_server_turn(env):
    ctx, router, pawn = env
    pawn.client = DropClient(speak="Già annotato.")
    router.handle("parliamo")
    key = pawn.conversation
    res = router.handle("nota: comprare il latte")
    assert res.intent == "note.drop" and res.reply == "Già annotato: comprare il latte."
    assert pawn.client.calls == []
    assert ctx.floor == "pawn" and pawn.conversation == key


def test_drop_failure_says_a_short_line(env):
    ctx, router, pawn = env
    pawn.client = DropClient(error=PawnError("HTTP 503: vault is not configured", status=503))
    ctx.lang = "en"
    res = router.handle("note: call Anna")
    assert res.reply == "I couldn't save the note."


@pytest.mark.parametrize(
    "said,lang,text,when",
    [
        ("ricordami tra qualche ora di chiamare Anna", "it", "chiamare Anna", "tra qualche ora"),
        ("ricordami di chiamare Anna domani alle 9", "it", "chiamare Anna", "domani alle 9"),
        ("Ricordami, tra un'ora e mezza, di spegnere il forno.", "it", "spegnere il forno", "tra un'ora e mezza"),
        ("ricordami tra un paio d'ore di chiamare Anna", "it", "chiamare Anna", "tra un paio d'ore"),
        ("ricordami domani alle 9 la riunione con Sean", "it", "la riunione con Sean", "domani alle 9"),
        ("promemoria: comprare il latte", "it", "comprare il latte", None),
        ("remind me tomorrow at 9 to send the invoice", "en", "send the invoice", "tomorrow at 9"),
        ("remind me in 2 hours to call Anna", "en", "call Anna", "in 2 hours"),
        ("remind me to call mom", "en", "call mom", None),
        ("Ricordasmi di buttare Windows.", "it", "buttare Windows", None),  # went to `cancel`
        ("ricorda mi di comprare il pane", "it", "comprare il pane", None),
        # A note with a time is a reminder; its text stays as said.
        ("Annotta di controllare le mail domani.", "it", "controllare le mail domani.", "domani"),
        ("segna : dentista giovedì", "it", "dentista giovedì", "giovedì"),
        ("annota alle 9 chiamare Anna", "it", "alle 9 chiamare Anna", "alle 9"),
    ],
)
def test_remind_posts_text_and_when(env, said, lang, text, when):
    ctx, router, pawn = env
    pawn.client = DropClient(speak="Ok, te lo ricordo alle 17:30.")
    pawn.device_id = "dev-1"
    ctx.lang = lang
    res = router.handle(said)
    assert res.intent == "note.remind" and res.source == "fastpath"
    assert res.reply == "Ok, te lo ricordo alle 17:30."
    # ``when`` is always sent ("" when no time was said): it makes the drop a reminder.
    row = {"text": text, "device_id": "dev-1", "lang": lang, "when": when or ""}
    assert pawn.client.drops == [row]
    assert pawn.client.calls == []
    assert ctx.floor is None and not pawn.in_conversation


@pytest.mark.parametrize(
    "said",
    [
        "ricordami tra dieci minuti",
        "ricordami fra cinque minuti per favore",
        "remind me in ten minutes",
    ],
)
def test_remind_without_body_stays_a_timer(env, said):
    _, router, pawn = env
    pawn.client = DropClient()
    assert router.classify(said).intent == "timer.set"


@pytest.mark.parametrize(
    "said", ["ricordami dove ho parcheggiato", "ricordami che ore sono", "ricordami", "remind me what I said"]
)
def test_no_remind_without_body(env, said):
    _, router, pawn = env
    pawn.client = DropClient()
    assert router.classify(said).intent != "note.remind"


def test_remind_failure_says_a_short_line(env):
    ctx, router, pawn = env
    pawn.client = DropClient(error=PawnError("HTTP 401: bad token", status=401))
    res = router.handle("ricordami domani di pagare la bolletta")
    assert res.intent == "note.remind"
    assert res.reply == "Il server ha rifiutato la nota."


def test_reminder_the_server_ignored_is_said_not_hidden(env):
    # pawn-server without the reminder code: it saves the text, sets no time.
    ctx, router, pawn = env
    pawn.client = DropClient(reminders=False)
    res = router.handle("ricordami tra un po' di buttare la pasta")
    assert res.intent == "note.remind"
    assert pawn.client.drops[0]["when"] == "tra un po'"
    assert res.reply == "Annotato: buttare la pasta. Ma il server non ha impostato il promemoria."


def test_duplicate_reminder_keeps_the_server_line(env):
    ctx, router, pawn = env
    client = DropClient(speak="Promemoria già impostato.", reminders=False)
    client.drop = lambda text, **kw: {"receipt": {"duplicate": True}, "speak": "Promemoria già impostato."}
    pawn.client = client
    assert router.handle("ricordami di buttare la pasta").reply == "Promemoria già impostato."


def test_model_picked_drop_uses_the_words_not_the_slot(env):
    ctx, router, pawn = env
    pawn.client = DropClient()
    ctx.utterance = "Segnati Windows Server duemilasedici."
    pawn.drop({"text": "Segnati Windows Server duemilasedici."}, ctx)
    assert pawn.client.drops[-1]["text"] == "Windows Server duemilasedici."
    ctx.utterance = "hmm tienimi a mente Windows Server"  # no head the parser knows
    pawn.drop({"text": "Segnati Windows Server"}, ctx)
    assert pawn.client.drops[-1]["text"] == "Windows Server"


def test_model_picked_remind_strips_the_head_from_its_slot(env):
    ctx, router, pawn = env
    pawn.client = DropClient()
    ctx.utterance = "mi raccomando non scordarti la pasta"
    pawn.remind({"text": "Ricordami di buttare la pasta", "when": ""}, ctx)
    assert pawn.client.drops[-1]["text"] == "buttare la pasta"


def test_readback_is_short_and_clean():
    assert readback("!task rivedere il budget.") == "rivedere il budget"
    long = " ".join(f"w{i}" for i in range(20))
    assert readback(long) == " ".join(f"w{i}" for i in range(12)) + "…"


def test_client_drop_sends_when_only_when_set(monkeypatch):
    from pawn_assistant.commands.builtin.pawn.client import PawnClient

    sent: list[tuple[str, str, Any]] = []
    client = PawnClient("http://x")
    monkeypatch.setattr(client, "_json", lambda method, path, body=None: sent.append((method, path, body)) or {})
    client.drop("latte", device_id="dev-1", lang="it")
    client.drop("chiamare Anna", lang="it", when="tra qualche ora")
    client.drop("comprare il latte", lang="it", when="")
    assert sent == [
        ("POST", "/v1/assistants/drops", {"text": "latte", "lang": "it", "device_id": "dev-1"}),
        ("POST", "/v1/assistants/drops", {"text": "chiamare Anna", "lang": "it", "when": "tra qualche ora"}),
        ("POST", "/v1/assistants/drops", {"text": "comprare il latte", "lang": "it", "when": ""}),
    ]


def test_local_replier_sees_what_pawn_said():
    from pawn_assistant.commands.local_reply import LocalReplier

    class LLM:
        def __init__(self) -> None:
            self.seen: list[list[dict[str, str]]] = []

        def stream_chat(self, messages, **_kw):
            self.seen.append(messages)
            yield "Si chiama Davide."

    ctx, router, pawn, reg = _chain_env(["pawn", "local"])
    try:
        llm = LLM()
        router.local_reply = LocalReplier(llm, dialog=ctx.dialog)
        router.handle("parliamo")
        router.handle("mi chiamo Davide")
        pawn.client.fail = True
        res = router.handle("come mi chiamo?")
        assert res.source == "local"
        contents = [m["content"] for m in llm.seen[-1]]
        assert contents[1:] == ["mi chiamo Davide", "Ciao, eccomi.", "come mi chiamo?"]
        assert [e.source for e in ctx.dialog.recent(5)] == ["pawn", "local"]
        pawn.client.fail = False
        pawn.down_until = 0.0
        router.handle("nuova conversazione")
        assert len(ctx.dialog) == 0
    finally:
        reg.shutdown()
