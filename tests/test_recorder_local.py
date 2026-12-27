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
from pawn_assistant.commands.builtin.recorder.local import LocalRecorderClient, RecorderHost, load_section
from pawn_assistant.configui.assistant import AssistantConfig
from pawn_assistant.config import load_settings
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
    port = _free_port()
    cfg = tmp_path / "pawn-assistant.yaml"
    cfg.write_text(
        "commands:\n  recorder:\n    enabled: true\n"
        f"recorder:\n  recording:\n    output_dir: audio/\n  api:\n    bind: 127.0.0.1:{port}\n    token: sekret\n",
        encoding="utf-8",
    )
    h = RecorderHost(cfg)
    h.backend, h.built, h.port = backend, built, port  # type: ignore[attr-defined]
    h.start()
    _wait(lambda: h.ready and h._httpd is not None)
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
    host.request_reload()
    _wait(lambda: host.session is not None and host.session is not first)
    assert len(host.built) == 2
    assert LocalRecorderClient(host).status()["recording"] is False


def test_reload_waits_for_the_take_to_stop(host):
    client = LocalRecorderClient(host)
    client.start()
    first = host.session
    host.request_reload()
    time.sleep(0.2)
    assert host.session is first
    client.stop()
    _wait(lambda: host.session is not None and host.session is not first)


def test_plugin_modes(tmp_path):
    cfg = tmp_path / "pawn-assistant.yaml"
    cfg.write_text("recorder:\n  api:\n    bind: 127.0.0.1:9999\n    token: abc\n", encoding="utf-8")
    cmd = RecorderCommand()
    cmd.configure({})
    assert cmd.embedded and isinstance(cmd.client, LocalRecorderClient)
    cmd.attach_to_service(cfg)  # `ask`: talk to the running serve instead
    assert not cmd.embedded and isinstance(cmd.client, RecorderClient)
    assert cmd.client.url == "http://127.0.0.1:9999" and cmd.client.token == "abc"

    cmd = RecorderCommand()
    cmd.configure({"mode": "remote", "url": "http://127.0.0.1:1234", "token": "t"})
    assert not cmd.embedded and cmd.client.url == "http://127.0.0.1:1234"


def test_recorder_section_resolves_output_dir_beside_the_yaml(tmp_path):
    from pawnai_recorder.core.config import AppConfig

    cfg = tmp_path / "pawn-assistant.yaml"
    cfg.write_text("recorder:\n  recording:\n    output_dir: takes/\n    chunk_size: 30\n", encoding="utf-8")
    section = load_section(cfg)
    app = AppConfig.from_mapping(section, base_dir=tmp_path)
    assert app.get("chunk_size") == 30
    assert app.get_output_dir() == tmp_path / "takes"
    assert load_section(tmp_path / "missing.yaml") == {}


def test_settings_ui_saves_recorder_keys_and_asks_for_a_reload(tmp_path):
    cfg = tmp_path / "pawn-assistant.yaml"
    cfg.write_text("# mine\nwake:\n  threshold: 0.4\n", encoding="utf-8")
    saved: list = []
    ui = AssistantConfig(load_settings(cfg), on_saved=saved.append)
    doc = ui.get()
    assert "recorder.s3.bucket" in doc["values"] and "recorder.api.bind" in doc["values"]
    assert "recorder.desktop.tray" not in doc["values"]
    res = ui.save({"recorder.recording.chunk_size": 60, "recorder.s3.secret_key": "x"})
    assert res["saved"] and sorted(res["apply"]["next_session"]) == ["recorder.recording.chunk_size", "recorder.s3.secret_key"]
    assert res["restart_pending"] == []  # no PAWN restart for recorder keys
    assert len(saved) == 1 and sorted(saved[0]) == ["recorder.recording.chunk_size", "recorder.s3.secret_key"]
    text = cfg.read_text(encoding="utf-8")
    assert "# mine" in text and load_section(cfg)["recording"]["chunk_size"] == 60
    secret = ui.get()["values"]["recorder.s3.secret_key"]
    assert secret["set"] and secret["value"] != "x"  # secrets never go back to the browser


def test_recorder_import_keeps_comments_and_pins_output_dir(tmp_path):
    from typer.testing import CliRunner

    from pawn_assistant.__main__ import app

    old = tmp_path / "old" / ".pawnai-recorder.yml"
    old.parent.mkdir()
    old.write_text("# old recorder\nrecording:\n  output_dir: audio/\ndesktop:\n  tray: true\napi:\n  token: t\n", encoding="utf-8")
    cfg = tmp_path / "pawn-assistant.yaml"
    cfg.write_text("wake:\n  threshold: 0.4\n", encoding="utf-8")
    run = CliRunner().invoke(app, ["recorder-import", str(old), "--config", str(cfg), "--yes"])
    assert run.exit_code == 0, run.output
    section = load_section(cfg)
    assert section["recording"]["output_dir"] == str(old.parent.resolve() / "audio") + "/"
    assert "tray" not in (section.get("desktop") or {})
    assert "# old recorder" in cfg.read_text(encoding="utf-8")
    again = CliRunner().invoke(app, ["recorder-import", str(old), "--config", str(cfg), "--yes"])
    assert again.exit_code == 1  # already there: needs --force
