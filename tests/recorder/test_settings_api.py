"""/config editing, /events stream and settings-triggered restart. No PortAudio."""

import json
import shutil
import threading
import time
import urllib.request
from pathlib import Path

import yaml

from pawnai_recorder.server.config_schema import SCHEMA
from pawnai_recorder.server.http import make_server, serve
from pawnai_recorder.server.settings import RecorderSettings

from .test_server import _call, _session

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = Path(__file__).resolve().parent / "data" / "standalone.example.yaml"


def _cfg(tmp_path: Path) -> Path:
    path = tmp_path / "config.yml"
    shutil.copy(EXAMPLE, path)
    return path


def _server(tmp_path, session, settings, token=""):
    httpd = make_server(session, tmp_path / "audio" / "recordings.jsonl", "127.0.0.1", 0, token=token, settings=settings)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1]


def test_schema_covers_every_example_key():
    raw = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))

    def walk(d, pre=""):
        for k, v in d.items():
            p = f"{pre}{k}"
            if isinstance(v, dict) and SCHEMA.field(p) is None:
                yield from walk(v, p + ".")
            else:
                yield p

    assert [p for p in walk(raw) if SCHEMA.field(p) is None] == []


def test_config_get_hides_secrets_and_patch_keeps_comments(tmp_path):
    cfg = _cfg(tmp_path)
    session = _session(tmp_path)
    settings = RecorderSettings(cfg, is_recording=lambda: session.is_recording)
    httpd, port = _server(tmp_path, session, settings, token="t0k")
    try:
        code, got = _call(session, port, "GET", "/config", token="t0k")
        assert code == 200
        assert got["values"]["s3.secret_key"] == {"value": None, "set": True}
        assert "your-secret-key" not in json.dumps(got)

        code, bad = _call(session, port, "PATCH", "/config", {"changes": {"recording.chunk_size": 1}}, token="t0k")
        assert code == 422 and "recording.chunk_size" in bad["errors"]

        code, saved = _call(
            session, port, "PATCH", "/config",
            {"changes": {"recording.chunk_size": 60, "desktop.tray": False}}, token="t0k",
        )
        assert code == 200 and saved["saved"] is True and saved["restart_when"] == "now"
        text = cfg.read_text(encoding="utf-8")
        assert "chunk_size: 60" in text
        assert "# Timestamp / filename formatting" in text  # comments survive
        assert yaml.safe_load(text)["desktop"] == {"tray": False}
        assert settings.restart_requested.is_set()

        code, reverted = _call(session, port, "POST", "/config/revert", token="t0k")
        assert code == 200
        assert "chunk_size: 120" in cfg.read_text(encoding="utf-8")
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_events_stream_snapshots_and_level(tmp_path):
    session = _session(tmp_path)
    httpd, port = _server(tmp_path, session, RecorderSettings(_cfg(tmp_path)))
    events = []

    def listen():
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/events", timeout=5) as resp:
            name = None
            for raw in resp:
                line = raw.decode("utf-8").rstrip("\n")
                if line.startswith("event: "):
                    name = line[7:]
                elif line.startswith("data: "):
                    events.append((name, json.loads(line[6:])))
                    if len(events) >= 4:
                        return

    t = threading.Thread(target=listen, daemon=True)
    t.start()
    try:
        time.sleep(0.3)
        code, _ = _call(session, port, "POST", "/sessions/start", {})
        assert code == 200
        t.join(4)
    finally:
        httpd.stopping.set()
        httpd.shutdown()
        httpd.server_close()
        if session.is_recording:
            session._stop_impl()
    names = [n for n, _ in events]
    assert names[0] == "snapshot" and events[0][1]["recording"] is False
    started = next(p for n, p in events if n == "snapshot" and p["recording"])
    assert started["take_first_chunk"] == 1 and started["chunk_size_sec"] == 120
    assert started["take_started_at"] and started["chunk_started_at"]
    assert "level" in names


def test_serve_restarts_after_save_only_when_idle(tmp_path):
    session = _session(tmp_path)
    settings = RecorderSettings(_cfg(tmp_path), is_recording=lambda: session.is_recording)
    stop = threading.Event()
    session._start_impl()
    settings.restart_requested.set()
    box = {}

    def run():
        box["restart"] = serve(session, tmp_path / "audio" / "r.jsonl", "127.0.0.1", 0, stop=stop, settings=settings)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    time.sleep(0.3)
    assert t.is_alive()  # recording: waits
    session._stop_impl()
    t.join(2)
    assert box["restart"] is True
