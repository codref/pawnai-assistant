"""Catalog and loopback HTTP tests. They do not open PortAudio."""

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml
from typer.testing import CliRunner

from pawnai_recorder.cli import app
from pawnai_recorder.core.config import AppConfig
from pawnai_recorder.core.log import RecordingLogger
from pawnai_recorder.core.session import RecordingSession
from pawnai_recorder.server.catalog import load_catalog, overlay_live
from pawnai_recorder.server.http import make_server, parse_bind, serve
from pawnai_recorder.server.runtime import build_session

runner = CliRunner()


class _Backend:
    """Stand-in for the microphone or sink backend."""

    def __init__(self, session_id: str = "261002120000") -> None:
        self.session_id = session_id

    def start_recording(self) -> dict:
        return {"session_id": self.session_id, "device_name": "Fake mic"}

    def stop_recording(self) -> None:
        return None

    def force_flush(self) -> bool:
        return True

    def get_current_db_level(self) -> float:
        return 10.0


def _session(tmp_path: Path) -> RecordingSession:
    audio = tmp_path / "audio"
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
    backend = _Backend()
    live._open_backend = lambda: backend  # type: ignore[method-assign]
    return live


def _request(port: int, method: str, path: str, body=None, token: str = ""):
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        return exc.code, json.loads(raw) if raw else {}


def _call(session, port, method, path, body=None, token=""):
    """Run the HTTP call off the main thread so audio ops can be drained."""
    box = {}

    def run() -> None:
        try:
            box["result"] = _request(port, method, path, body, token)
        except Exception as exc:  # pragma: no cover - assertion path
            box["exc"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    deadline = time.time() + 3
    while worker.is_alive() and time.time() < deadline:
        session.drain_audio_ops()
        time.sleep(0.01)
    worker.join(0.2)
    assert not worker.is_alive(), "request blocked; main thread did not drain audio ops"
    if "exc" in box:
        raise box["exc"]
    return box["result"]


def test_parse_bind_accepts_only_loopback():
    assert parse_bind("127.0.0.1:8765") == ("127.0.0.1", 8765)
    for bad in ("0.0.0.0:8765", "localhost:8765", "127.0.0.1", ":8765"):
        try:
            parse_bind(bad)
        except ValueError as exc:
            assert "127.0.0.1" in str(exc)
        else:
            raise AssertionError(bad)


def test_explicit_config_resolves_output_dir_beside_the_file(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    (cfg_dir / "config.yml").write_text(
        yaml.safe_dump({
            "recording": {"output_dir": "audio"},
            "api": {"token": "sekret"},
        }),
        encoding="utf-8",
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    config = AppConfig(cfg_dir / "config.yml")
    assert config.get_output_dir() == cfg_dir / "audio"
    assert config.get_api_token() == "sekret"
    assert not (elsewhere / "audio").exists()


def test_catalog_orders_sessions_and_upload_flags(tmp_path):
    log_path = tmp_path / "recordings.jsonl"
    rows = [
        {
            "type": "session",
            "event": "start",
            "session_id": "older",
            "device_name": "Mic",
            "format": "flac",
            "started_at": "2026-10-01T10:00:00",
        },
        {
            "type": "chunk",
            "session_id": "older",
            "chunk_index": 1,
            "file_path": "audio/older_01.flac",
            "duration_sec": 120,
            "s3_object_key": "older/older_01.flac",
            "s3_uploaded": True,
        },
        {
            "type": "note",
            "session_id": "older",
            "id": "old",
            "at": "2026-10-01T10:00:01",
            "text": "from older",
        },
        {
            "type": "session",
            "event": "end",
            "session_id": "older",
            "ended_at": "2026-10-01T10:02:00",
            "total_duration_sec": 120,
            "chunk_count": 1,
        },
        {
            "type": "session",
            "event": "start",
            "session_id": "newer",
            "device_name": "Mic",
            "started_at": "2026-10-02T10:00:00",
        },
        {
            "type": "chunk",
            "session_id": "newer",
            "chunk_index": 1,
            "file_path": "audio/newer_01.flac",
            "duration_sec": 30,
            "s3_uploaded": False,
        },
        {
            "type": "note",
            "session_id": "newer",
            "id": "ab12",
            "at": "2026-10-02T10:00:10",
            "text": "decision",
        },
        "not json",
    ]
    log_path.write_text("\n".join(json.dumps(row) if isinstance(row, dict) else row for row in rows))

    sessions = load_catalog(log_path)
    assert [item["session_id"] for item in sessions] == ["newer", "older"]
    older = sessions[1]
    assert older["chunks"][0]["s3_uploaded"] is True
    assert older["chunks"][0]["status"] == "uploaded"
    assert older["chunks"][0]["filename"] == "older_01.flac"
    assert older["uploaded_count"] == 1
    newer = sessions[0]
    assert newer["chunks"][0]["s3_uploaded"] is False
    assert newer["chunks"][0]["status"] == "saved"
    assert newer["notes"][0]["text"] == "decision"

    overlaid = overlay_live(sessions, {
        "recording": True,
        "session_id": "newer",
        "session_label": "Standup",
        "elapsed_sec": 40,
        "db": 12,
        "device_name": "Fake mic",
        "last_error": None,
        "chunks": [
            {
                "index": 1,
                "file_path": "audio/newer_01.flac",
                "status": "uploaded",
                "duration_sec": 30,
                "s3_object_key": "newer/newer_01.flac",
            },
            {
                "index": 2,
                "file_path": "audio/newer_02.flac",
                "status": "saving",
                "duration_sec": 0,
                "s3_object_key": None,
            },
            {
                "index": 9,
                "file_path": "audio/older_09.flac",
                "status": "uploaded",
                "duration_sec": 1,
                "s3_object_key": "nope",
            },
        ],
        "notes": [
            {"id": "ab12", "at": "2026-10-02T10:00:10", "text": "decision", "offset_sec": 10},
            {"id": "old", "at": "2026-10-01T10:00:01", "text": "from older", "offset_sec": 1},
        ],
    })
    assert overlaid[0]["session_id"] == "newer"
    assert overlaid[0]["recording"] is True
    assert overlaid[0]["session_label"] == "Standup"
    indexes = [chunk["chunk_index"] for chunk in overlaid[0]["chunks"]]
    assert indexes == [1, 2]
    assert overlaid[0]["chunks"][0]["status"] == "uploaded"
    assert overlaid[0]["chunks"][0]["s3_uploaded"] is True
    assert overlaid[0]["chunks"][1]["status"] == "saving"
    assert overlaid[0]["uploaded_count"] == 1
    assert overlaid[0]["notes"][0]["offset_sec"] == 10
    assert all(note["id"] != "old" for note in overlaid[0]["notes"])
    assert overlaid[1]["session_id"] == "older"


def test_catalog_groups_takes_that_share_a_session_name(tmp_path):
    log_path = tmp_path / "recordings.jsonl"
    rows = [
        {
            "type": "session",
            "event": "start",
            "session_id": "take-a",
            "session_label": "standup",
            "started_at": "2026-10-01T10:00:00",
        },
        {
            "type": "chunk",
            "session_id": "take-a",
            "chunk_index": 1,
            "file_path": "audio/take-a_01.flac",
            "started_at": "2026-10-01T10:00:00",
            "duration_sec": 10,
            "s3_uploaded": True,
        },
        {
            "type": "session",
            "event": "start",
            "session_id": "take-b",
            "session_label": "standup",
            "started_at": "2026-10-02T10:00:00",
        },
        {
            "type": "chunk",
            "session_id": "take-b",
            "chunk_index": 1,
            "file_path": "audio/take-b_01.flac",
            "started_at": "2026-10-02T10:00:00",
            "duration_sec": 12,
            "s3_uploaded": False,
        },
    ]
    log_path.write_text("\n".join(json.dumps(row) for row in rows))
    sessions = load_catalog(log_path)
    assert len(sessions) == 1
    assert sessions[0]["session_label"] == "standup"
    assert sessions[0]["session_id"] == "take-b"
    assert [chunk["filename"] for chunk in sessions[0]["chunks"]] == [
        "take-a_01.flac",
        "take-b_01.flac",
    ]
    assert sessions[0]["take_ids"] == ["take-b", "take-a"]
    assert sessions[0]["named"] is True


def test_http_controls_session_without_portaudio(tmp_path):
    session = _session(tmp_path)
    log_path = tmp_path / "audio" / "recordings.jsonl"
    httpd = make_server(
        session,
        log_path,
        "127.0.0.1",
        0,
        token="secret",
        list_devices=lambda: [{"name": "Fake mic"}],
        list_sinks=lambda: [{"name": "Speakers"}],
    )
    thread = threading.Thread(target=httpd.serve_forever, name="test-http", daemon=True)
    thread.start()
    port = httpd.server_address[1]
    try:
        health, health_body = _call(session, port, "GET", "/health")
        assert health == 200
        assert health_body["ok"] is True

        status, denied = _call(session, port, "GET", "/status")
        assert status == 401
        assert denied["error"] == "unauthorized"

        devices, device_body = _call(session, port, "GET", "/devices", token="secret")
        assert devices == 200
        assert device_body["devices"][0]["name"] == "Fake mic"

        code, started = _call(
            session,
            port,
            "POST",
            "/sessions/start",
            {"session_label": "Standup"},
            token="secret",
        )
        assert code == 200
        assert started["recording"] is True
        assert started["session_id"] == "261002120000"
        assert started["session_label"] == "Standup"

        again, conflict = _call(
            session, port, "POST", "/sessions/start", {}, token="secret",
        )
        assert again == 409
        assert conflict["error"] == "already recording"

        noted, note_body = _call(
            session,
            port,
            "POST",
            "/sessions/notes",
            {"text": "ship it"},
            token="secret",
        )
        assert noted == 200
        assert note_body["note"]["text"] == "ship it"

        flushed, flush_body = _call(session, port, "POST", "/sessions/flush", token="secret")
        assert flushed == 200
        assert flush_body["recording"] is True

        listed, list_body = _call(session, port, "GET", "/sessions", token="secret")
        assert listed == 200
        assert list_body["sessions"][0]["session_id"] == "261002120000"
        assert list_body["sessions"][0]["recording"] is True

        missing, missing_body = _call(
            session, port, "GET", "/sessions/does-not-exist", token="secret",
        )
        assert missing == 404
        assert missing_body["error"] == "session not found"

        shot, shot_body = _call(
            session, port, "POST", "/sessions/screenshot", token="secret",
        )
        assert shot == 409
        assert "screen capture" in shot_body["error"]

        stopped, stop_body = _call(session, port, "POST", "/sessions/stop", token="secret")
        assert stopped == 200
        assert stop_body["recording"] is False

        idle, idle_body = _call(session, port, "POST", "/sessions/flush", token="secret")
        assert idle == 409
        assert idle_body["error"] == "not recording"
    finally:
        httpd.shutdown()
        httpd.server_close()
        if session.is_recording:
            session.stop()


def test_build_session_stays_idle_until_a_client_starts(tmp_path, monkeypatch):
    cfg = tmp_path / "config.yml"
    cfg.write_text(
        yaml.safe_dump({"recording": {"output_dir": "takes"}}),
        encoding="utf-8",
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    session = build_session(AppConfig(cfg))
    try:
        assert session.is_recording is False
        assert (tmp_path / "takes").is_dir()
        assert not (elsewhere / "takes").exists()
    finally:
        session.close()


def test_build_session_reads_diarize_mode_from_config(tmp_path):
    cfg = tmp_path / "config.yml"
    cfg.write_text(
        yaml.safe_dump(
            {
                "recording": {"output_dir": "takes"},
                "queue": {"transcribe_diarize": {"mode": "per_chunk"}},
            }
        ),
        encoding="utf-8",
    )
    session = build_session(AppConfig(cfg))
    try:
        assert session.diarize_mode == "per_chunk"
    finally:
        session.close()


def test_build_session_diarize_mode_flag_overrides_yaml(tmp_path):
    cfg = tmp_path / "config.yml"
    cfg.write_text(
        yaml.safe_dump(
            {
                "recording": {"output_dir": "takes"},
                "queue": {"transcribe_diarize": {"mode": "end_of_session"}},
            }
        ),
        encoding="utf-8",
    )
    session = build_session(AppConfig(cfg), diarize_mode="per_chunk")
    try:
        assert session.diarize_mode == "per_chunk"
    finally:
        session.close()


def test_serve_loop_drains_audio_ops_on_the_calling_thread(tmp_path):
    session = _session(tmp_path)
    log_path = tmp_path / "audio" / "recordings.jsonl"
    stop = threading.Event()
    ready = threading.Event()
    box = {}

    def on_ready(address) -> None:
        box["port"] = address[1]
        ready.set()

    def client() -> None:
        try:
            assert ready.wait(2)
            deadline = time.time() + 2
            while time.time() < deadline:
                try:
                    box["result"] = _request(
                        box["port"], "POST", "/sessions/start", {"session_label": "loop"},
                    )
                    break
                except urllib.error.URLError:
                    time.sleep(0.02)
        finally:
            stop.set()

    threading.Thread(target=client, daemon=True).start()
    serve(session, log_path, "127.0.0.1", 0, token="", stop=stop, ready=on_ready)
    status, body = box["result"]
    assert status == 200
    assert body["session_id"] == "261002120000"
    assert body["session_label"] == "loop"
    assert session.is_recording is False


def test_screenshot_output_follows_the_desktop_session(monkeypatch):
    from pawnai_recorder.server.runtime import _screenshot_output

    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    assert _screenshot_output({}) == ""
    assert _screenshot_output({"screenshot_output": False}) is None
    assert _screenshot_output({"screenshot_output": "DP-1"}) == "DP-1"


def test_serve_help_and_rejected_bind():
    help_result = runner.invoke(app, ["serve", "--help"])
    assert help_result.exit_code == 0
    assert "--config" in help_result.stdout
    assert "--bind" in help_result.stdout
    assert "--diarize-mode" in help_result.stdout

    rejected = runner.invoke(app, ["serve", "--bind", "0.0.0.0:8765"])
    assert rejected.exit_code != 0
    assert "127.0.0.1" in rejected.stdout


def test_serve_rejects_unknown_diarize_mode(tmp_path):
    cfg = tmp_path / "config.yml"
    cfg.write_text(
        yaml.safe_dump({"recording": {"output_dir": str(tmp_path / "takes")}}),
        encoding="utf-8",
    )
    result = runner.invoke(
        app, ["serve", "--config", str(cfg), "--diarize-mode", "sometimes"]
    )
    assert result.exit_code != 0
    combined = f"{result.stdout}\n{result.stderr}".lower()
    assert "diarize mode" in combined