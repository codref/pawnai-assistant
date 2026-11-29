"""The in-process recorder (commands.recorder.mode: embedded). No PortAudio: a fake backend."""

from __future__ import annotations

import json
import socket
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from pawn_assistant.commands.builtin.recorder import RecorderCommand
from pawn_assistant.commands.builtin.recorder.client import RecorderClient, RecorderError
from pawn_assistant.commands.builtin.recorder.local import LocalRecorderClient, RecorderHost, resolve_config
from pawnai_recorder.core.log import RecordingLogger
from pawnai_recorder.core.session import RecordingSession


class _Backend:
    session_id = "261129120000"

    def __init__(self) -> None:
        self.threads: list[str] = []

    def start_recording(self) -> dict:
        self.threads.append(threading.current_thread().name)
        return {"session_id": "261129120000", "device_name": "Fake mic"}

    def stop_recording(self) -> None:
        self.threads.append(threading.current_thread().name)

    def force_flush(self) -> bool:
        return True

    def get_current_db_level(self) -> float:
        return -20.0


def _fake_session(audio: Path, backend: _Backend) -> RecordingSession:
    live = RecordingSession(
        output_dir=str(audio),
        rate=16000,
        chunk_size=120,
        file_format="flac",
        gain=1.0,
        device_id=None,
        sink=None,
        conversation_id=None,
        upload_enabled=False,
        verbose=False,
        timestamp_format="{ts}",
        datetime_format="%y%m%d%H%M%S",
        session_label=None,
        recording_logger=RecordingLogger(audio / "recordings.jsonl"),
        queue_producer=None,
        queue_job_config={"transcribe_diarize": {"mode": "end_of_session"}},
    )
    live._open_backend = lambda: backend  # type: ignore[method-assign]
    return live


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait(cond, timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError("condition not met in time")


@pytest.fixture
def host(tmp_path, monkeypatch):
    backend = _Backend()
    built: list[RecordingSession] = []

    def build(_cfg, **_kw):
        s = _fake_session(tmp_path / "audio", backend)
        built.append(s)
        return s

    monkeypatch.setattr("pawnai_recorder.server.runtime.build_session", build)
    cfg = tmp_path / "recorder.yaml"
    cfg.write_text("recording:\n  output_dir: audio/\napi:\n  token: sekret\n", encoding="utf-8")
    port = _free_port()
    h = RecorderHost(cfg, bind=f"127.0.0.1:{port}")
    h.backend, h.built, h.port = backend, built, port  # type: ignore[attr-defined]
    h.start()
    _wait(lambda: h.ready)
    yield h
    h.stop()


def test_audio_ops_run_on_the_recorder_audio_thread(host):
    client = LocalRecorderClient(host)
    snap = client.start("standup")
    assert snap["recording"] is True and snap["session_label"] == "standup"
    assert client.status()["recording"] is True
    client.stop()
    assert host.backend.threads == ["pawn-recorder-audio", "pawn-recorder-audio"]


def test_api_errors_become_recorder_errors(host):
    client = LocalRecorderClient(host)
    with pytest.raises(RecorderError) as exc:
        client.stop()
    assert exc.value.status == 409 and exc.value.message == "not recording"
    with pytest.raises(RecorderError) as exc:
        client.call("GET", "/nope")
    assert exc.value.status == 404


def test_events_start_with_a_snapshot_and_follow_changes(host):
    client = LocalRecorderClient(host)
    stream = client.events(timeout=1.0)
    name, first = next(stream)
    assert name == "snapshot" and first["recording"] is False
    client.start()
    seen = []
    for name, payload in stream:
        seen.append(name)
        if name == "snapshot" and payload["recording"]:
            break
    assert "snapshot" in seen
    stream.close()
    client.stop()


def test_loopback_api_stays_up_for_obsidian(host):
    with urllib.request.urlopen(f"http://127.0.0.1:{host.port}/health", timeout=2) as resp:
        assert json.loads(resp.read()) == {"ok": True}
    remote = RecorderClient(f"http://127.0.0.1:{host.port}", "sekret")
    assert remote.status()["recording"] is False
    with pytest.raises(RecorderError) as exc:
        RecorderClient(f"http://127.0.0.1:{host.port}").status()
    assert exc.value.status == 401


def test_saved_settings_reload_the_recorder_in_place(host):
    first = host.session
    host.settings.restart_requested.set()
    _wait(lambda: host.session is not None and host.session is not first)
    assert len(host.built) == 2
    assert LocalRecorderClient(host).status()["recording"] is False


def test_reload_waits_for_the_take_to_stop(host):
    client = LocalRecorderClient(host)
    client.start()
    first = host.session
    host.settings.restart_requested.set()
    time.sleep(0.2)
    assert host.session is first
    client.stop()
    _wait(lambda: host.session is not None and host.session is not first)


def test_plugin_modes(tmp_path):
    cfg = tmp_path / "r.yaml"
    cfg.write_text("api:\n  token: abc\n", encoding="utf-8")
    cmd = RecorderCommand()
    cmd.configure({"config": str(cfg), "bind": "127.0.0.1:9999"})
    assert cmd.embedded and isinstance(cmd.client, LocalRecorderClient)
    cmd.attach_to_service()  # `ask`: talk to the running serve instead
    assert not cmd.embedded and isinstance(cmd.client, RecorderClient)
    assert cmd.client.url == "http://127.0.0.1:9999" and cmd.client.token == "abc"

    cmd = RecorderCommand()
    cmd.configure({"mode": "remote", "url": "http://127.0.0.1:1234", "token": "t"})
    assert not cmd.embedded and cmd.client.url == "http://127.0.0.1:1234"


def test_resolve_config(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert resolve_config(None) == tmp_path / "home/.config/pawn-assistant/recorder.yaml"
    (tmp_path / "pawn-recorder.yaml").write_text("{}", encoding="utf-8")
    assert resolve_config(None) == (tmp_path / "pawn-recorder.yaml").resolve()
    assert resolve_config("x.yaml") == (tmp_path / "x.yaml").resolve()
