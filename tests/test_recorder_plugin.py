"""Recorder plugin: snapshot diffs → HUD events, intents, client errors. No recorder needed."""

from pawn_assistant.commands.base import CommandContext
from pawn_assistant.commands.builtin.recorder import RecorderCommand
from pawn_assistant.commands.builtin.recorder.client import RecorderError
from pawn_assistant.commands.builtin.recorder.relay import RecorderRelay, diff_events, status_of
from pawn_assistant.commands.ui import UiBridge


def snap(recording=False, chunks=(), notes=(), shots=(), err=None, first=1, elapsed=0.0):
    return {
        "recording": recording,
        "session_id": "261129100000",
        "session_label": "",
        "elapsed_sec": elapsed,
        "chunks": [{"index": i, "status": s, "duration_sec": 120.0, "file_path": f"c{i}.flac"} for i, s in chunks],
        "notes": [{"id": f"n{i}", "text": t} for i, t in enumerate(notes)],
        "screenshots": [{"id": f"s{i}", "output": o} for i, o in enumerate(shots)],
        "last_error": err,
        "take_first_chunk": first,
        "chunk_size_sec": 120,
        "chunk_elapsed_sec": 10.0,
        "pending_uploads": sum(1 for _, s in chunks if s == "saving"),
        "screenshots_enabled": True,
        "device_name": "mic",
    }


def names(events):
    return [e["name"] for e in events]


def test_diff_follows_a_take():
    a = snap()
    b = snap(recording=True)
    c = snap(recording=True, chunks=[(1, "saving")])
    d = snap(recording=True, chunks=[(1, "diarize_published")], notes=["call Marco"])
    e = snap(recording=True, chunks=[(1, "diarize_published"), (2, "upload_failed")], shots=["DP-1"], err="upload failed")
    f = snap(recording=False, chunks=[(1, "diarize_published"), (2, "upload_failed")], elapsed=250.0)
    assert diff_events(None, a) == []
    assert names(diff_events(a, b)) == ["session_started"]
    assert names(diff_events(b, c)) == ["chunk_closed"]
    assert names(diff_events(c, d)) == ["chunk_uploaded", "job_queued", "note_added"]
    assert names(diff_events(d, e)) == ["upload_failed", "screenshot_taken", "error"]
    stopped = diff_events(e, f)
    assert names(stopped) == ["session_stopped"]
    assert stopped[0]["chunks"] == 2 and stopped[0]["elapsed_sec"] == 250.0


def test_status_only_shows_this_takes_chunks():
    s = status_of(snap(recording=True, chunks=[(1, "uploaded"), (2, "uploaded"), (3, "saving")], first=3), True)
    assert [c["index"] for c in s["chunks"]] == [3]
    assert s["pending_uploads"] == 1
    assert status_of(None, False) == {"reachable": False, "recording": False}


def test_relay_publishes_status_and_events_and_marks_reachable():
    out = []
    relay = RecorderRelay(client=None, publish=out.append)
    relay.handle("snapshot", snap())
    relay.handle("snapshot", snap(recording=True))
    relay.handle("level", {"db": 87.5, "peaks": [0.1, 0.5]})
    ops = [(m["op"], m.get("name")) for m in out]
    assert ops == [("status", None), ("event", "session_started"), ("status", None), ("level", None)]
    assert relay.status["recording"] is True and relay.reachable
    assert out[-1]["db"] == -32.5 and out[-1]["peaks"] == [0.1, 0.5]


def test_level_of_maps_recorder_scale_to_dbfs_and_cleans_peaks():
    from pawn_assistant.commands.builtin.recorder.relay import level_of

    assert level_of({"db": 0}) == {"db": -120.0, "peaks": []}
    assert level_of({"db": 130, "peaks": [2, -1, "x", 0.25]}) == {"db": 0.0, "peaks": [1.0, 0.0, 0.25]}
    assert level_of({"db": None})["db"] == -120.0


class FakeClient:
    def __init__(self, fail=None):
        self.calls = []
        self.fail = fail
        self.token = ""

    def _do(self, name, *args):
        self.calls.append((name, *args))
        if self.fail:
            raise self.fail
        return {"elapsed_sec": 754.0, "recording": True}

    def start(self, label=None, sink=None, device_id=None):
        return self._do("start", label)

    def combined(self, action=None, body=None):
        return self._do("combined", action)

    def stop(self):
        return self._do("stop")

    def note(self, text):
        return self._do("note", text)

    def status(self):
        return self._do("status")


def _cmd(client):
    cmd = RecorderCommand()
    cmd.client = client
    return cmd, CommandContext(lang="it")


def test_note_fast_match_extracts_text():
    cmd = RecorderCommand()
    assert cmd.fast_match("aggiungi una nota chiamare marco domani").slots == {"text": "chiamare marco domani"}
    assert cmd.fast_match("nota comprare il latte").slots == {"text": "comprare il latte"}
    assert cmd.fast_match("che ore sono") is None


def test_start_and_sink_fast_matches():
    cmd = RecorderCommand()
    m = cmd.fast_match("registra la riunione come standup settimanale")
    assert (m.intent, m.slots) == ("recording.start", {"name": "standup settimanale"})
    m = cmd.fast_match("start recording as weekly sync")
    assert m.slots == {"name": "weekly sync"}
    assert cmd.fast_match("inizia a registrare") is None  # plain start goes through the matcher
    assert cmd.fast_match("ricrea il sink combinato").slots == {"action": "recreate"}
    assert cmd.fast_match("remove the combined sink").slots == {"action": "remove"}


def test_start_body_always_carries_the_label():
    from pawn_assistant.commands.builtin.recorder.client import start_body

    assert start_body(None, None, None) == {"session_label": None}
    assert start_body("  ", None, 4) == {"session_label": None, "device_id": 4}
    assert start_body("demo", "combined_io.monitor", 4) == {"session_label": "demo", "sink": "combined_io.monitor"}


def test_past_sessions_dedupes_by_label():
    from pawn_assistant.server.recorder_routes import past_sessions

    rows = past_sessions([
        {"session_id": "2611", "session_label": "demo", "take_ids": ["2611", "2610"], "started_at": "b"},
        {"session_id": "2609", "session_label": "demo", "started_at": "a"},
        {"session_id": "2608", "session_label": "2608"},
    ])
    assert [r["label"] for r in rows] == ["demo", "2608"]
    assert rows[0]["takes"] == 2 and rows[0]["named"] is True
    assert rows[1]["named"] is False


def test_intents_reply_and_map_errors():
    cmd, ctx = _cmd(FakeClient())
    assert cmd.start({}, ctx) == "Registrazione avviata."
    assert cmd.client.calls[-1] == ("start", None)
    assert cmd.start({"name": "standup"}, ctx) == "Registrazione avviata in standup."
    assert cmd.client.calls[-1] == ("start", "standup")
    assert cmd.combined({"action": "rimuovi"}, ctx) == "Sink combinato rimosso."
    assert cmd.client.calls[-1] == ("combined", "remove")
    assert cmd.stop({}, ctx) == "Registrazione fermata dopo 12 minuti."
    assert cmd.note({"text": "chiamare Marco"}, ctx) == "Nota aggiunta."
    assert cmd.status_intent({}, ctx) == "Sì, registro da 12 minuti."
    cmd, ctx = _cmd(FakeClient(RecorderError(409, "already recording")))
    assert cmd.start({}, ctx) == "Sto già registrando."
    cmd, ctx = _cmd(FakeClient(RecorderError(0, "down")))
    assert cmd.stop({}, ctx) == "Il registratore non risponde."


def test_session_window_opens_and_lingers_after_stop():
    sent = []
    cmd = RecorderCommand()
    cmd.ctx = CommandContext(ui=UiBridge(emit=sent.append))
    on = status_of(snap(recording=True), True)
    cmd._on_change(on, [{"name": "session_started"}])
    assert cmd.ctx.ui.is_open("recorder:session")
    cmd._on_change({**on, "elapsed_sec": 5.0}, [])
    off = status_of(snap(recording=False), True)
    cmd._on_change(off, [{"name": "session_stopped"}])
    assert cmd._closer is not None
    cmd._closer.cancel()
    assert [m["op"] for m in sent] == ["open", "update", "update"]


# --------------------------------------------------------------------------- during a take


class NoteClient:
    def __init__(self):
        self.calls = []

    def note(self, text):
        self.calls.append(("note", text))
        return {}

    def stop(self):
        self.calls.append(("stop",))
        return {"elapsed_sec": 61}


def _take_router(llm=None):
    from pawn_assistant.commands.registry import CommandRegistry
    from pawn_assistant.commands.router import CommandRouter

    ctx = CommandContext(lang="it")
    reg = CommandRegistry(config={"pawn": {"server_url": "http://x"}}, entry_points=False)
    router = CommandRouter(ctx=ctx, registry=reg, llm=llm, chain=["pawn"])
    recorder = reg.get("recorder")
    recorder.client = NoteClient()
    if recorder.relay is not None:
        recorder.relay.stop()
    pawn = reg.get("pawn")
    pawn.ask = lambda *_a: (_ for _ in ()).throw(AssertionError("the meeting reached Pawn"))
    ctx.taking = True
    return router, recorder


class _NoModel:
    resident = True

    def parse(self, text):
        raise AssertionError("the meeting reached the model")


def test_every_note_phrase_goes_to_the_recording():
    router, recorder = _take_router()
    for text in (
        "nota: chiamare Marco", "Annota chiamare Marco", "prendi nota chiamare Marco", "segna chiamare Marco",
        "aggiungi una nota chiamare Marco", "nota chiamare Marco", "Note: chiamare Marco", "take a note chiamare Marco",
        "hey pawn, nota: chiamare Marco",
    ):
        for door in (router.handle, router.handle_take):
            recorder.client.calls.clear()
            assert door(text).intent == "recording.note", text
            assert recorder.client.calls == [("note", "chiamare Marco")], text


def test_note_phrases_go_to_pawn_when_no_take_runs():
    router, recorder = _take_router()
    router.ctx.taking = False
    router.registry.get("pawn")._post_drop = lambda body, when, ctx: f"inbox {body}"
    assert router.handle("nota: chiamare Marco").intent == "note.drop"
    assert recorder.client.calls == []


def test_mark_and_stop_work_and_everything_else_is_refused_without_a_model():
    router, recorder = _take_router(_NoModel())
    assert router.handle_take("segna questo momento").intent == "recording.mark"
    assert router.handle_take("mark this").intent == "recording.mark"
    assert [c[0] for c in recorder.client.calls] == ["note", "note"]
    assert router.handle_take("ferma la registrazione").intent == "recording.stop"
    assert router.ctx.taking is False  # known at once, not with the next snapshot
    router.ctx.taking = True
    recorder.client.calls.clear()
    for text in (
        "che ore sono", "ricordami di chiamare Anna domani", "metti un timer di 5 minuti", "stop",
        "secondo me dovremmo spedire venerdì e poi vediamo cosa succede con il cliente la settimana prossima",
    ):
        res = router.handle_take(text)
        assert res.rule == "take-refused" and res.reply == "Non durante una registrazione.", text
    assert recorder.client.calls == []


def test_typed_reminder_still_works_during_a_take():
    router, _recorder = _take_router()
    seen = []
    router.registry.get("pawn")._post_drop = lambda body, when, ctx, **_k: seen.append(body) or "ok"
    assert router.handle("ricordami di chiamare Anna domani").intent == "note.remind"


def test_relay_reports_source_and_delivery():
    ok = {**snap(recording=True), "source": {"ok": True, "gaps": []}, "state": "recording"}
    lost = {**snap(recording=True, err="no audio from the source: x"), "source": {"ok": False, "lost_sec": 3.2, "gaps": []}}
    back = {**snap(recording=True), "source": {"ok": True, "gaps": [{"at_sec": 5, "duration_sec": 4.0}]}}
    assert names(diff_events(ok, lost)) == ["source_lost"]
    events = diff_events(lost, back)
    assert names(events) == ["source_restored"] and events[0]["gap_sec"] == 4.0
    st = status_of({**back, "delivery": {"takes": 1, "chunks_total": 7, "chunks_waiting": 5, "error": None}}, True)
    assert st["source"]["gaps_sec"] == 4.0
    assert st["delivery"] == {"done": 2, "total": 7, "error": None}
    old = status_of(snap(recording=True), True)  # an older recorder says none of this
    assert old["source"]["ok"] is True and old["delivery"] is None and old["state"] == "recording"
