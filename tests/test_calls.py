"""Call briefings: the card, its one sentence, Record and the link to the event."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from pawn_assistant.commands import CommandContext, CommandRouter
from pawn_assistant.commands.builtin.calls import parse_time, session_name
from pawn_assistant.commands.builtin.pawn.client import PawnError
from pawn_assistant.commands.builtin.recorder.client import RecorderError
from pawn_assistant.commands.registry import CommandRegistry

NOW = datetime(2026, 12, 28, 14, 0).astimezone()


def at(minutes):
    return (NOW + timedelta(minutes=minutes)).replace(tzinfo=None).isoformat(timespec="minutes")


def event(eid="ev1", title="Product weekly", start=10, minutes=60, **extra):
    return {
        "id": eid, "title": title, "start": at(start), "end": at(start + minutes),
        "attendees": ["Ada Lovelace <ada@example.com>", "Bob"], "topics": ["Q1"], "prep": "",
        "meeting_url": "https://meet.example/x", **extra,
    }


class Server:
    configured = True

    def __init__(self):
        self.rows = [event()]
        self.linked, self.prepared = [], []
        self.fail = 0

    def events(self, date_from, date_to):
        self.asked = (date_from, date_to)
        if self.fail:
            raise PawnError("unreachable")
        return self.rows

    def link_event(self, event_id, session_id):
        if self.fail:
            self.fail -= 1
            raise PawnError("unreachable")
        self.linked.append((event_id, session_id))

    def prepare_event(self, event_id):
        self.prepared.append(event_id)
        self.rows = [{**r, "prep": "- ask about Q1"} for r in self.rows]


class Recorder:
    def __init__(self):
        self.started = []
        self.error = None

    def start(self, label=None, sink=None, device_id=None):
        if self.error:
            raise self.error
        self.started.append((label, sink))
        return {"session_label": label}

    def status(self):
        return {"recording": True, "session_label": "running take"}


@pytest.fixture
def rig():
    ctx = CommandContext(lang="it")
    reg = CommandRegistry(
        config={"pawn": {"server_url": "http://x"}, "device": {"start_threads": False}}, entry_points=False
    )
    router = CommandRouter(ctx=ctx, registry=reg, llm=None, chain=[])
    server, rec = Server(), Recorder()
    recorder, calls = reg.get("recorder"), reg.get("calls")
    reg.get("pawn").client = server
    if recorder.relay is not None:
        recorder.relay.stop()
    recorder.client = rec
    calls.now, calls.sleep, calls.spawn = (lambda: NOW), (lambda _s: None), (lambda fn: fn())
    yield SimpleNamespace(ctx=ctx, reg=reg, router=router, server=server, rec=rec, calls=calls, dev=reg.get("device"))
    reg.shutdown()


BRIEF = {
    "event_id": "ev1", "title": "Product weekly", "start": NOW.isoformat(), "minutes": 10,
    "attendees": ["Ada Lovelace <ada@example.com>", "Bob"], "join_url": "https://meet.example/x",
    "commitments": ["You owe them: the budget"],
}
WID = "calls:ev1"


def _brief(**extra):
    return {**BRIEF, "start": (NOW + timedelta(minutes=10)).isoformat(), **extra}


def _said(ctx):
    out = []
    while not ctx.alerts.empty():
        out.append(ctx.alerts.get_nowait().text)
    return out


def test_brief_opens_a_card_and_says_one_sentence(rig):
    assert rig.dev.execute("call_brief", _brief()) == ("ok", {"shown": True, "spoken": True}, "")
    data = rig.ctx.ui.data(WID)
    assert data["title"] == "Product weekly" and data["commitments"] == ["You owe them: the budget"]
    assert data["start_ms"] == round((NOW + timedelta(minutes=10)).timestamp() * 1000)
    assert _said(rig.ctx) == ["Tra 10 minuti: Product weekly, con Ada e Bob."]


def test_silent_during_a_take(rig):
    rig.ctx.may_speak = lambda: False
    assert rig.dev.execute("call_brief", _brief())[1] == {"shown": True, "spoken": False}
    assert _said(rig.ctx) == [] and rig.ctx.ui.is_open(WID)


def test_advertised_only_while_the_module_is_on(rig):
    assert "call_brief" in rig.dev.capabilities()
    rig.reg.set_enabled("calls", False)
    assert "call_brief" not in rig.dev.capabilities()
    assert rig.dev.execute("call_brief", _brief())[0] == "error"


def test_bad_briefs(rig):
    assert rig.dev.execute("call_brief", {"title": "x"})[0] == "error"
    rig.dev.execute("call_brief", _brief(join_url="javascript:alert(1)"))
    assert rig.ctx.ui.data(WID)["join_url"] == ""


@pytest.mark.parametrize("lang, minutes, people, text", [
    ("en", 5, ["Ada", "Bob", "Carl", "Dan"], "In 5 minutes: Sync, with Ada, Bob, Carl and 1 more."),
    ("en", 1, [], "In a minute: Sync."),
    ("it", -3, ["ada@example.com"], "È già iniziata: Sync, con ada."),
])
def test_sentence(rig, lang, minutes, people, text):
    rig.ctx.lang = lang
    brief = {"title": "Sync", "start": (NOW + timedelta(minutes=minutes)).isoformat(), "attendees": people}
    assert rig.calls.sentence(brief) == text


def test_record_names_links_and_gives_insights_the_event(rig):
    rig.dev.execute("call_brief", _brief())
    rig.calls.on_ui_action(WID, "record", {"sink": "combined_io.monitor"})
    assert rig.rec.started == [("Product weekly 2026-12-28", "combined_io.monitor")]
    assert rig.server.linked == [("ev1", "Product weekly 2026-12-28")]
    assert rig.reg.get("insights").event_id == "ev1"
    assert rig.ctx.ui.data(WID)["session"] == "Product weekly 2026-12-28"


def test_record_links_a_take_that_already_runs(rig):
    rig.rec.error = RecorderError(409, "already recording")
    rig.dev.execute("call_brief", _brief())
    rig.calls.on_ui_action(WID, "record", {})
    assert rig.server.linked == [("ev1", "running take")]


def test_record_failure_is_shown_and_forgets_the_event(rig):
    rig.rec.error = RecorderError(500, "no such source")
    rig.dev.execute("call_brief", _brief())
    rig.calls.on_ui_action(WID, "record", {})
    assert rig.ctx.ui.data(WID)["error"] == "no such source"
    assert rig.server.linked == [] and rig.reg.get("insights").event_id == ""


def test_link_is_retried_and_a_final_failure_is_shown(rig):
    rig.dev.execute("call_brief", _brief())
    rig.server.fail = 2
    rig.calls.on_ui_action(WID, "record", {})
    assert len(rig.server.linked) == 1
    rig.server.fail = 3
    rig.calls._link("ev1", "s")
    assert "not linked" in rig.ctx.ui.data(WID)["error"]


def test_snooze_brings_it_back(rig):
    later = []
    rig.calls._later = lambda _wid, seconds, fn: later.append((seconds, fn))
    rig.dev.execute("call_brief", _brief())
    _said(rig.ctx)
    rig.calls.on_ui_action(WID, "snooze", {})
    assert not rig.ctx.ui.is_open(WID)
    seconds, again = later[-1]
    assert seconds == 300
    rig.calls.now = lambda: NOW + timedelta(minutes=5)
    again()
    assert rig.ctx.ui.is_open(WID) and _said(rig.ctx) == ["Tra 5 minuti: Product weekly, con Ada e Bob."]


def test_full_prep_is_written_when_missing(rig):
    rig.dev.execute("call_brief", _brief())
    rig.calls.on_ui_action(WID, "prep", {})
    assert rig.server.prepared == ["ev1"]
    data = rig.ctx.ui.data(WID)
    assert (data["prep"], data["prep_state"]) == ("- ask about Q1", "ready")


def test_prep_failure_is_shown(rig):
    rig.dev.execute("call_brief", _brief())
    rig.server.fail = 99
    rig.calls.on_ui_action(WID, "prep", {})
    assert rig.ctx.ui.data(WID)["prep_state"] == "failed"


def test_what_meetings_today(rig):
    rig.server.rows = [
        event("b", "Budget", 120), event("a", "Standup", -20, 30), event("old", "Breakfast", -300, 30),
        event("t", "Tomorrow", 24 * 60), {**event("d", "Holiday"), "start": "2026-12-28", "end": ""},
        event("c", "Cancelled", 60, cancelled=True),
    ]
    res = rig.router.handle("che riunioni ho oggi?")
    assert res.intent == "calls.today"
    assert res.reply == "Oggi hai 2 riunioni: alle 13:40 Standup, alle 16:00 Budget."
    assert rig.server.asked == ("2026-12-28", "2026-12-29")
    rig.server.rows = []
    assert rig.router.handle("che riunioni ho oggi").reply == "Oggi non hai altre riunioni."
    rig.server.fail = 1
    assert rig.router.handle("che riunioni ho oggi").reply == "Non riesco a leggere il calendario."


def test_prepare_me_for_the_next_call(rig):
    rig.server.rows = [event("now", "Running", -10), event("ev1", start=30)]
    res = rig.router.handle("preparami per la prossima call")
    assert res.intent == "calls.prep"
    assert res.reply.startswith("Product weekly, alle 14:30, con Ada e Bob.")
    assert rig.ctx.ui.data(WID)["prep"] == "- ask about Q1" and rig.server.prepared == ["ev1"]


def test_suggestion_for_a_take(rig):
    rig.server.rows = [event("later", start=90), event("ev1", start=20)]
    got = rig.calls.current()
    assert (got["event_id"], got["label"]) == ("ev1", "Product weekly 2026-12-28")
    rig.calls._cached = (-1e9, [])
    rig.server.rows = [event("run", "Running", -10), event("ev1", start=20)]
    assert rig.calls.current()["event_id"] == "run"
    rig.calls._cached = (-1e9, [])
    rig.server.rows = [event(start=90)]
    assert rig.calls.current() is None


def test_routes_suggest_and_link(rig, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from pawn_assistant.configui.assistant import AssistantConfig
    from pawn_assistant.server.recorder_routes import install_recorder_routes

    app = FastAPI()
    install_recorder_routes(app, AssistantConfig(tmp_path / "a.yaml"), lambda: SimpleNamespace(commands=rig.reg))
    client = TestClient(app)
    assert client.get("/api/recorder/event").json()["event"]["event_id"] == "ev1"
    body = {"label": "Mine", "event_id": "ev1"}
    assert client.post("/api/recorder/start", json=body).json() == {"session_label": "Mine"}
    assert rig.server.linked == [("ev1", "Mine")]
    client.post("/api/recorder/start", json={"label": "Other"})
    assert len(rig.server.linked) == 1
    rig.calls._cached = (-1e9, [])
    rig.server.fail = 1
    assert client.get("/api/recorder/event").json() == {"event": None}


def test_names_and_times():
    start = parse_time("2026-12-28T15:00:00+01:00")
    assert session_name("Q1 / plan: *final*", start) == "Q1 plan final 2026-12-28"
    assert session_name("///", start) == "Call 2026-12-28"
    assert parse_time("2026-12-28") is None and parse_time("Tx") is None
