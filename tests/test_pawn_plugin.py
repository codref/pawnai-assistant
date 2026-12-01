"""Pawn agent plugin: conversation floor, keypad unlock, relock, SSE client."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from pawn_assistant.commands import CommandContext, CommandRouter
from pawn_assistant.commands.builtin.pawn import CHAT_WIDGET, KEYPAD_WIDGET, PawnCommand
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
    assert ctx.floor_listen_ms == 8000.0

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


def test_unlock_expires_and_resets_on_end(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    router.handle("sblocca le sessioni")
    pawn.on_ui_action(KEYPAD_WIDGET, "submit", {"code": "4321"})
    pawn.clock.t += 15 * 60 + 1
    router.handle("ciao")
    assert pawn.client.calls[-1]["access"] == "chat"

    router.handle("sblocca le sessioni")
    pawn.on_ui_action(KEYPAD_WIDGET, "submit", {"code": "4321"})
    router.handle("fine conversazione")
    router.handle("parliamo")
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


def test_floor_timeout_ends_unless_keypad_open(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    router.handle("sblocca le sessioni")
    pawn.on_floor_timeout(ctx)
    assert ctx.floor == "pawn"  # paused while the code is being typed
    ctx.ui.close(KEYPAD_WIDGET)
    pawn.on_floor_timeout(ctx)
    assert ctx.floor is None and _alerts(ctx)[-1] == "Ok, a dopo."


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
    ctx, router, _ = env
    loop = _loop(router)
    router.handle("parliamo")
    loop._on_followup_timeout()
    assert ctx.floor is None and loop.calls == ["idle"]
    assert _alerts(ctx)[-1] == "Ok, a dopo."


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


def test_unlock_does_not_survive_a_wake(env):
    ctx, router, pawn = env
    router.handle("parliamo")
    router.handle("sblocca le sessioni")
    pawn.on_ui_action(KEYPAD_WIDGET, "submit", {"code": "4321"})
    pawn.on_ui_action(CHAT_WIDGET, "close", {})
    router.handle("parliamo")
    router.handle("ciao")
    assert pawn.client.calls[-1]["access"] == "chat"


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
