"""Live insights: they follow a take, stay silent and never get in its way."""

from __future__ import annotations

import http.server
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from pawn_assistant.backends.edge_client import EdgeClient, EdgeError
from pawn_assistant.commands.builtin.insights.engine import InsightsEngine
from pawn_assistant.commands.registry import CommandRegistry
from pawn_assistant.commands.router import CommandRouter
from pawn_assistant.commands.base import CommandContext

GOLDEN = json.loads((Path(__file__).parent / "contracts" / "live" / "insights.json").read_text("utf-8"))
RATE = 1000  # small arrays; the engine only counts seconds
SAID = " ".join(f"word{i}" for i in range(30))


def wait_for(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached")


def loud(seconds):
    return np.full(int(seconds * RATE), 5000, dtype=np.int16)


def quiet(seconds):
    return np.zeros(int(seconds * RATE), dtype=np.int16)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class Rig:
    def __init__(self, **kw):
        self.clock = Clock()
        self.asked, self.pieces, self.views = [], [], []
        self.said = SAID
        self.answer = lambda p: {"summary": "s", "topics": ["budget"], "cards": []}
        self.engine = InsightsEngine(
            transcribe=self._transcribe, ask=self._ask, on_change=self.views.append, clock=self.clock, **kw
        )

    def _transcribe(self, samples, rate):
        self.pieces.append(len(samples) / rate)
        return self.said

    def _ask(self, payload):
        if not payload["text"]:
            raise EdgeError("HTTP 422", status=422)
        self.asked.append(payload)
        return self.answer(payload)

    def listening(self):
        self.engine.start()
        wait_for(lambda: self.engine.view()["state"] == "listening")
        return self.engine


def card(text, kind="question"):
    return {"kind": kind, "text": text, "why": "w", "quote": "q"}


@pytest.fixture
def rig():
    r = Rig()
    yield r
    r.engine.drop()


def test_pieces_end_at_a_pause_or_at_thirty_seconds(rig):
    engine = rig.listening()
    for _ in range(22):
        engine.feed(loud(1), RATE)
    engine.feed(quiet(1), RATE)
    wait_for(lambda: rig.pieces == [23.0])
    for _ in range(30):
        engine.feed(loud(1), RATE)
    wait_for(lambda: rig.pieces == [23.0, 30.0])


def test_asks_once_a_minute_and_carries_the_summary(rig):
    engine = rig.listening()
    engine.feed(loud(30), RATE)
    wait_for(lambda: len(rig.pieces) == 1)
    time.sleep(0.05)
    assert rig.asked == []  # not a minute yet
    rig.clock.t = 61
    engine.feed(loud(30), RATE)
    wait_for(lambda: len(rig.asked) == 1)
    assert rig.asked[0]["text"] == f"{SAID} {SAID}" and rig.asked[0]["summary"] == ""
    rig.clock.t = 122
    engine.feed(loud(30), RATE)
    wait_for(lambda: len(rig.asked) == 2)
    assert rig.asked[1]["text"] == SAID and rig.asked[1]["summary"] == "s"


def test_little_speech_is_not_worth_a_question(rig):
    engine = rig.listening()
    rig.said, rig.clock.t = "only four words here", 61
    engine.feed(loud(30), RATE)
    wait_for(lambda: len(rig.pieces) == 1)
    time.sleep(0.05)
    assert rig.asked == []


def test_cards_are_spread_over_time_and_all_in_the_recap(rig):
    engine = rig.listening()
    rig.answer = lambda p: {"summary": "s", "topics": ["a"], "cards": [card("One?"), card("Two?")]}
    rig.clock.t = 61
    engine.feed(loud(30), RATE)
    wait_for(lambda: len(engine.view()["cards"]) == 1)
    time.sleep(1.2)  # the worker looked again: still one
    assert [c["text"] for c in engine.view()["cards"]] == ["One?"]
    rig.clock.t = 125
    wait_for(lambda: len(engine.view()["cards"]) == 2)
    rig.answer = lambda p: {"summary": "end", "topics": ["b"], "cards": [card("Three?")]}
    engine.feed(loud(5), RATE)
    engine.finish()
    wait_for(lambda: engine.view()["state"] == "recap")
    view = engine.view()
    assert [c["text"] for c in view["cards"]] == ["One?", "Two?", "Three?"]
    assert view["topics"] == ["a", "b"] and view["summary"] == "end"
    assert rig.asked[-1]["shown"] == ["One?", "Two?"]


def test_failed_question_keeps_the_text(rig):
    engine = rig.listening()

    def broken(_p):
        raise EdgeError("HTTP 502", status=502)

    rig.answer, rig.clock.t = broken, 61
    engine.feed(loud(30), RATE)
    wait_for(lambda: engine.view()["state"] == "offline")
    rig.answer, rig.clock.t = (lambda p: {"summary": "ok", "topics": [], "cards": []}), 130
    wait_for(lambda: engine.view()["summary"] == "ok")
    assert rig.asked[-1]["text"] == SAID and engine.view()["state"] == "listening"


def test_a_slow_server_never_blocks_the_recorder(rig):
    gate = threading.Event()
    rig.engine.transcribe = lambda s, r: gate.wait(5) and ""
    engine = rig.listening()
    t0 = time.monotonic()
    for _ in range(40):  # 20 minutes of audio
        engine.feed(loud(30), RATE)
    assert time.monotonic() - t0 < 1.0
    assert engine._take.pieces.qsize() <= 6
    gate.set()


def test_older_server_ends_it(rig):
    def missing(_p):
        raise EdgeError("HTTP 404", status=404, unreachable=True)

    rig.engine.ask = missing
    rig.engine.start()
    wait_for(lambda: rig.engine.view()["state"] == "unsupported")
    rig.engine.feed(loud(30), RATE)
    rig.engine.finish()
    assert rig.pieces == [] and rig.engine.view()["state"] == "unsupported"


def test_a_new_take_forgets_the_old_one(rig):
    engine = rig.listening()
    rig.answer = lambda p: {"summary": "old", "topics": ["old"], "cards": [card("Old?")]}
    rig.clock.t = 61
    engine.feed(loud(30), RATE)
    wait_for(lambda: engine.view()["cards"])
    engine.finish()
    engine.start()
    wait_for(lambda: engine.view()["state"] == "listening")
    assert engine.view()["cards"] == [] and engine.view()["topics"] == []


def test_paused_hears_nothing(rig):
    engine = rig.listening()
    engine.pause(True)
    engine.feed(loud(30), RATE)
    time.sleep(0.05)
    assert rig.pieces == [] and engine.view()["state"] == "paused"


# ------------------------------------------------------------------ plugin


class Notes:
    def __init__(self):
        self.notes = []

    def note(self, text):
        self.notes.append(text)
        return {}


@pytest.fixture
def plugin(monkeypatch):
    sent = []
    ctx = CommandContext(lang="it")
    ctx.ui.emit = sent.append
    reg = CommandRegistry(config={"pawn": {"server_url": "http://x"}}, entry_points=False)
    router = CommandRouter(ctx=ctx, registry=reg, llm=None, chain=[])
    recorder, cmd = reg.get("recorder"), reg.get("insights")
    recorder.client = Notes()
    if recorder.relay is not None:
        recorder.relay.stop()
    ctx.remote = SimpleNamespace(cfg=SimpleNamespace(server_url="http://x", token="", asr=("remote", "local"), asr_model=""))
    rig = Rig()
    cmd.engine.transcribe, cmd.engine.ask, cmd.engine.clock = rig._transcribe, rig._ask, rig.clock
    rig.answer = lambda p: {"summary": "s", "topics": ["budget"], "cards": [card("Quanto costa?")]}
    yield SimpleNamespace(ctx=ctx, reg=reg, router=router, recorder=recorder, cmd=cmd, rig=rig, sent=sent)
    reg.shutdown()


def _record(p, on=True):
    p.recorder._on_change({"recording": on}, [{"name": "session_started" if on else "session_stopped"}])


def _with_card(p):
    _record(p)
    wait_for(lambda: p.ctx.ui.is_open("insights:main"))
    p.rig.clock.t = 61
    p.cmd.engine.feed(loud(30), RATE)
    wait_for(lambda: p.cmd.engine.view()["cards"])
    return p.cmd.engine.view()["cards"][0]["id"]


def test_follows_a_take_silently_and_ends_with_a_recap(plugin):
    _with_card(plugin)
    _record(plugin, on=False)
    wait_for(lambda: plugin.ctx.ui.data("insights:main").get("state") == "recap")
    assert plugin.ctx.alerts.empty()
    plugin.cmd.on_ui_action("insights:main", "close", {})
    assert not plugin.ctx.ui.is_open("insights:main")


def test_pinned_card_becomes_a_note_once(plugin):
    cid = _with_card(plugin)
    for _ in range(2):
        plugin.cmd.on_ui_action("insights:main", "pin", {"id": cid})
    assert plugin.recorder.client.notes == ["Domanda: Quanto costa?"]
    assert plugin.ctx.ui.data("insights:main")["cards"][0]["pinned"] is True
    plugin.cmd.on_ui_action("insights:main", "dismiss", {"id": cid})
    assert plugin.ctx.ui.data("insights:main")["cards"] == []


def test_show_and_hide_by_voice_during_a_take(plugin):
    _with_card(plugin)
    plugin.ctx.taking = True
    assert plugin.router.handle_take("nascondi gli insight").intent == "insights.hide"
    assert not plugin.ctx.ui.is_open("insights:main")
    plugin.cmd.engine.dismiss("x")  # an update must not bring it back
    assert not plugin.ctx.ui.is_open("insights:main")
    assert plugin.router.handle_take("mostra gli insight").intent == "insights.show"
    assert plugin.ctx.ui.is_open("insights:main")


def test_pause_is_remembered_and_showing_resumes(plugin):
    _with_card(plugin)
    plugin.cmd.on_ui_action("insights:main", "pause", {})
    _record(plugin, on=False)
    plugin.cmd.on_ui_action("insights:main", "close", {})
    _record(plugin)
    wait_for(lambda: plugin.cmd.engine.view()["state"] == "paused")
    assert not plugin.ctx.ui.is_open("insights:main")
    plugin.cmd.on_ui_action("insights:main", "toggle", {})  # the I key
    assert plugin.ctx.ui.is_open("insights:main") and not plugin.cmd.paused


def test_nothing_without_a_server_or_when_switched_off(plugin):
    plugin.ctx.remote = None
    _record(plugin)
    assert plugin.cmd.engine.view()["state"] == "idle"
    assert plugin.cmd.show_window() is False
    _record(plugin, on=False)
    plugin.ctx.remote = SimpleNamespace(cfg=SimpleNamespace(server_url="http://x", token="", asr=("remote",), asr_model=""))
    plugin.reg.set_enabled("insights", False)
    _record(plugin)
    assert plugin.cmd.engine.view()["state"] == "idle"


def test_transcribes_on_the_server_without_the_command_prompt(plugin):
    from pawn_assistant.commands.builtin.insights import InsightsCommand

    calls = []
    plugin.cmd._client = SimpleNamespace(asr=lambda wav, **kw: calls.append(kw) or {"text": " ciao "})
    plugin.ctx.languages = lambda: ("it", "en")
    tone = (np.sin(np.arange(48000) / 5) * 8000).astype(np.int16)
    assert InsightsCommand._transcribe(plugin.cmd, tone, 48000) == "ciao"
    assert calls == [{"model": "", "languages": "it,en"}]
    assert InsightsCommand._transcribe(plugin.cmd, np.zeros(48000, dtype=np.int16), 48000) == ""
    assert len(calls) == 1
    # Speech recognition kept local by the user: the audio does not leave.
    plugin.ctx.remote.cfg.asr = ("local",)
    plugin.ctx.asr = SimpleNamespace(transcribe=lambda a, r: SimpleNamespace(text=f"{len(a)} {r}"))
    assert InsightsCommand._transcribe(plugin.cmd, tone, 48000) == "16000 16000"
    assert len(calls) == 1


def test_contract_with_the_server():
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            seen.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            body = json.dumps(GOLDEN["response"]).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    out = EdgeClient(f"http://127.0.0.1:{srv.server_port}").insights(GOLDEN["request"])
    srv.server_close()
    assert out == GOLDEN["response"] and seen == [("/v1/pawn/live/insights", GOLDEN["request"])]


def test_tap_survives_whatever_order_the_recorder_is_built_in():
    from pawn_assistant.commands.builtin.recorder.local import RecorderHost

    taps = []
    host = RecorderHost(None)
    host.tap(print)
    assert host.audio_taps == [print]
    host.session = SimpleNamespace(add_tap=taps.append)
    host.tap(len)
    assert taps == [len]
