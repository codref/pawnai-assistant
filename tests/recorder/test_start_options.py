"""/sessions/start options and the /capture routes of RecorderService (no PortAudio)."""

from __future__ import annotations

import pytest

from pawnai_recorder.core import pulse_combined as pc
from pawnai_recorder.server.service import ApiError, RecorderService


class FakeSession:
    def __init__(self, sink=None, device_id=None):
        self.sink = sink
        self.device_id = device_id
        self.session_label = None
        self.is_recording = False
        self.started_with: list[tuple] = []
        self.new_session: list[bool] = []
        self.elapsed = 0.0
        self.last_value = ""

    def start(self, new_session=False):
        self.started_with.append((self.session_label, self.sink, self.device_id))
        self.new_session.append(new_session)
        self.last_value = self.session_label or f"auto-{len(self.started_with)}"
        if new_session:
            self.elapsed = 0.0
        self.elapsed += 30.0
        self.is_recording = True

    def elapsed_sec(self):
        return self.elapsed

    def session_value(self):
        return self.last_value

    def stop(self):
        self.is_recording = False

    def snapshot(self):
        return {"recording": self.is_recording, "session_label": self.session_label}


def _svc(tmp_path, capture=None, **kw):
    session = FakeSession(**kw)
    return session, RecorderService(session, tmp_path / "log.jsonl", capture=capture)


def _take(svc, session, body):
    svc.handle("POST", "/sessions/start", body)
    svc.handle("POST", "/sessions/stop", {})
    return session.started_with[-1]


def test_label_does_not_stick_between_takes(tmp_path):
    session, svc = _svc(tmp_path)
    assert _take(svc, session, {"session_label": "standup"})[0] == "standup"
    assert _take(svc, session, {})[0] is None  # auto-generated name again
    assert _take(svc, session, {"session_label": None})[0] is None
    assert _take(svc, session, {"session_label": "  standup "})[0] == "standup"  # attach to the past one


def test_new_recording_restarts_the_clock_unless_label_is_reused(tmp_path):
    session, svc = _svc(tmp_path)
    _take(svc, session, {})
    _take(svc, session, {})
    assert session.new_session == [True, True]
    assert session.elapsed == 30.0
    _take(svc, session, {"session_label": "Standup"})
    _take(svc, session, {"session_label": "Standup"})
    assert session.new_session[-2:] == [True, False]
    assert session.elapsed == 60.0
    _take(svc, session, {"session_label": "Retro"})
    assert session.new_session[-1] is True
    assert session.elapsed == 30.0


def test_source_falls_back_to_configured_default(tmp_path):
    session, svc = _svc(tmp_path, sink="combined_io.monitor")
    assert _take(svc, session, {"device_id": 3})[1:] == (None, 3)
    assert _take(svc, session, {})[1:] == ("combined_io.monitor", None)
    assert _take(svc, session, {"sink": "x.monitor"})[1:] == ("x.monitor", None)


def test_capture_route_reports_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(pc, "status", lambda: {"available": True, "active": False})
    _, svc = _svc(tmp_path, capture={"combined": {"ensure_on_start": True}}, device_id=2)
    code, body = svc.handle("GET", "/capture", None)
    assert code == 200
    assert body["defaults"] == {"sink": None, "device_id": 2}
    assert body["combined"]["ensure_on_start"] is True


def test_combined_actions_use_settings_and_refuse_while_recording(tmp_path, monkeypatch):
    seen = {}

    def fake_create(mic=None, speaker=None):
        seen.update(mic=mic, speaker=speaker)
        return {"active": True, "steps": ["ok"]}

    monkeypatch.setitem(pc.ACTIONS, "create", fake_create)
    session, svc = _svc(tmp_path, capture={"combined": {"mic": "cfg_mic"}})
    code, body = svc.handle("POST", "/capture/combined/create", {"speaker": "spk"})
    assert code == 200 and body["active"] is True
    assert seen == {"mic": "cfg_mic", "speaker": "spk"}

    session.is_recording = True
    with pytest.raises(ApiError) as exc:
        svc.handle("POST", "/capture/combined/create", {})
    assert exc.value.status == 409
    with pytest.raises(ApiError) as exc:
        svc.handle("POST", "/capture/combined/bogus", {})
    assert exc.value.status == 404


def test_combined_maps_missing_pactl_to_503(tmp_path, monkeypatch):
    def boom(**_):
        raise pc.PulseError("pactl not found", missing=True)

    monkeypatch.setitem(pc.ACTIONS, "remove", boom)
    _, svc = _svc(tmp_path)
    with pytest.raises(ApiError) as exc:
        svc.handle("POST", "/capture/combined/remove", {})
    assert exc.value.status == 503


def test_ensure_on_start_creates_combined_before_the_take(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(pc, "create", lambda mic=None, speaker=None: calls.append((mic, speaker)) or {})
    session, svc = _svc(tmp_path, capture={"combined": {"ensure_on_start": True, "speaker": "spk"}})
    _take(svc, session, {"sink": "alsa.monitor"})
    assert calls == []
    _take(svc, session, {"sink": "combined_io.monitor"})
    assert calls == [(None, "spk")]
