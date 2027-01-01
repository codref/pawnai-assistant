"""Settings UI backend: schema validation, comment-keeping writes, live apply, API."""

import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient

from pawn_assistant.config import Settings, load_settings
from pawn_assistant.configui import yamlio
from pawn_assistant.configui.assistant import AssistantConfig, SettingsError
from pawn_assistant.configui.assistant_schema import SCHEMA
from pawn_assistant.configui.spec import Field, coerce
from pawn_assistant.server.app import create_app

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "pawn-assistant.example.yaml"


@pytest.fixture
def cfg_file(tmp_path):
    path = tmp_path / "pawn-assistant.yaml"
    shutil.copy(EXAMPLE, path)
    return path


def _config(path, **overrides):
    settings = load_settings(path, overrides=overrides)
    return AssistantConfig(settings, overrides=overrides)


# --------------------------------------------------------------------- spec


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        (Field("x", "int", 0, min=0, max=10), "7", 7),
        (Field("x", "float", 0.0, min=0, max=1), 0.5, 0.5),
        (Field("x", "bool", False), "yes", True),
        (Field("x", "device", None, nullable=True), "3", 3),
        (Field("x", "device", None, nullable=True), "pulse", "pulse"),
        (Field("x", "device", None, nullable=True), None, None),
        (Field("x", "list", [], options=("all",)), "all", "all"),
        (Field("x", "list", []), "a, b,,c", ["a", "b", "c"]),
        (Field("x", "map", {}), {"radio 105": "s16526"}, {"radio 105": "s16526"}),
        (Field("x", "enum", "a", options=("a", True, False), free=True), "True", True),
    ],
)
def test_coerce_ok(field, value, expected):
    assert coerce(field, value) == expected


@pytest.mark.parametrize(
    ("field", "value"),
    [
        (Field("x", "int", 0, min=0, max=10), 11),
        (Field("x", "int", 0), 1.5),
        (Field("x", "float", 0.0), "abc"),
        (Field("x", "float", 0.0), True),
        (Field("x", "bool", False), "maybe"),
        (Field("x", "enum", "a", options=("a", "b")), "c"),
        (Field("x", "str", ""), None),
        (Field("x", "map", {}), ["a"]),
    ],
)
def test_coerce_rejects(field, value):
    with pytest.raises(ValueError):
        coerce(field, value)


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


# --------------------------------------------------------------------- yaml io


def test_write_keeps_comments_and_only_touches_edits(cfg_file):
    before = cfg_file.read_text(encoding="utf-8")
    data = yamlio.load(cfg_file)
    yamlio.apply(
        data,
        {
            "wake.threshold": 0.62,
            "commands.radio.prefer": ["Italian"],
            "commands.newplugin.url": "http://x:1",  # new sub-section
            "newsection.key": 1,  # new top-level section
        },
    )
    backup = yamlio.write(cfg_file, data)
    after = cfg_file.read_text(encoding="utf-8")
    assert backup is not None and backup.read_text(encoding="utf-8") == before
    assert "# HUD \"stirring\" band (below threshold)." in after
    assert "  threshold: 0.62" in after
    assert "prefer: [Italian]" in after
    assert "  newplugin:\n    url: http://x:1" in after
    assert after.rstrip().endswith("newsection:\n  key: 1")  # appended at the end
    assert yaml.safe_load(after)["commands"]["radio"]["volume"] == 70
    changed = [line for line in after.splitlines() if line not in before.splitlines()]
    assert len(changed) == 6, changed  # the four edits (two new sections = 2 lines each)


def test_reset_removes_key_and_restore_backup(cfg_file):
    data = yamlio.load(cfg_file)
    yamlio.apply(data, {}, ["wake.stir_threshold"])
    yamlio.write(cfg_file, data)
    assert "stir_threshold" not in cfg_file.read_text(encoding="utf-8")
    assert yamlio.restore_backup(cfg_file)
    assert "stir_threshold: 0.25" in cfg_file.read_text(encoding="utf-8")


# --------------------------------------------------------------------- service


def test_get_hides_secrets(cfg_file):
    text = cfg_file.read_text(encoding="utf-8").replace('token: ""', 'token: "s3cret"', 1)
    cfg_file.write_text(text, encoding="utf-8")
    got = _config(cfg_file).get()
    assert got["values"]["commands.pawn.token"] == {"value": None, "set": True}
    assert "s3cret" not in str(got)
    assert got["values"]["wake.threshold"] == {"value": 0.5, "set": True}
    assert got["values"]["commands.recorder.url"]["set"] is False


def test_validate_reports_errors_and_diff(cfg_file):
    c = _config(cfg_file)
    res = c.validate({"wake.threshold": 2, "nope.x": 1, "vad.silence_end_ms": 900, "tts.voice": "it_IT-riccardo-x_low"})
    assert set(res["errors"]) == {"wake.threshold", "nope.x"}
    assert [d["path"] for d in res["diff"]] == ["tts.voice"]  # 900 is unchanged
    assert res["apply"]["restart"] == ["tts.voice"]


def test_save_applies_live_and_marks_restart(cfg_file):
    seen = []
    c = _config(cfg_file)
    c.on_live = lambda s, paths: seen.extend(paths)
    res = c.save({"wake.threshold": 0.66, "vad.silence_end_ms": 750, "asr.model": "base"})
    assert res["saved"] is True
    assert c.settings.wake_threshold == 0.66 and c.settings.silence_end_ms == 750
    assert c.settings.whisper_model != "base"  # restart-level: not applied
    assert sorted(seen) == ["vad.silence_end_ms", "wake.threshold"]
    assert res["restart_pending"] == ["asr.model"]
    assert load_settings(cfg_file).whisper_model == "base"


def test_save_rejects_invalid_without_writing(cfg_file):
    before = cfg_file.read_text(encoding="utf-8")
    with pytest.raises(SettingsError) as exc:
        _config(cfg_file).save({"wake.threshold": "loud"})
    assert exc.value.status == 422
    assert cfg_file.read_text(encoding="utf-8") == before


def test_cli_override_wins_over_live_edit(cfg_file):
    c = _config(cfg_file, wake_threshold=0.3)
    assert "wake.threshold" in c.get()["overridden"]
    res = c.save({"wake.threshold": 0.8})
    assert res["applied_live"] == []
    assert c.settings.wake_threshold == 0.3


def test_revert_restores_previous_file(cfg_file):
    c = _config(cfg_file)
    c.save({"beep.volume": 0.9})
    res = c.revert()
    assert [d["path"] for d in res["diff"]] == ["beep.volume"]
    assert c.settings.beep_volume == 0.25
    with pytest.raises(SettingsError):
        c.revert()  # the backup was consumed


def test_first_save_creates_the_file(tmp_path, monkeypatch):
    target = tmp_path / "cfg" / "config.yaml"
    monkeypatch.setattr("pawn_assistant.configui.assistant.DEFAULT_PATH", target)
    c = AssistantConfig(Settings())
    c.save({"beep.volume": 0.5})
    assert yaml.safe_load(target.read_text(encoding="utf-8")) == {"beep": {"volume": 0.5}}
    assert c.settings.config_path == str(target)


# --------------------------------------------------------------------- api


class _FakeLoop:
    def __init__(self):
        self.capture = SimpleNamespace(device_info=SimpleNamespace(name="mic"))
        self.gain = SimpleNamespace(state=lambda: None)
        self.commands = SimpleNamespace(describe=list, assets=lambda: {"js": [], "css": []})
        self.ctx = SimpleNamespace(ui=SimpleNamespace(snapshot=list))
        self._meter_interval = 0.05

    def start(self):
        pass

    def stop(self):
        pass

    def snapshot_status(self):
        return {"state": "IDLE"}


def test_api_round_trip(cfg_file):
    settings = load_settings(cfg_file)
    app = create_app(settings, wake_loop=_FakeLoop())
    origin = {"origin": f"http://127.0.0.1:{settings.port}"}
    with TestClient(app) as client:
        got = client.get("/api/settings/assistant").json()
        assert got["path"] == str(cfg_file)
        assert any(s["path"] == "wake" for s in got["schema"]["sections"])
        bad = client.patch("/api/settings/assistant", json={"changes": {"wake.threshold": 5}}, headers=origin)
        assert bad.status_code == 422 and "wake.threshold" in bad.json()["detail"]["errors"]
        res = client.patch("/api/settings/assistant", json={"changes": {"hud.meter_hz": 10}}, headers=origin)
        assert res.status_code == 200 and res.json()["applied_live"] == ["hud.meter_hz"]
        assert app.state.pawn["loop"]._meter_interval == pytest.approx(0.1)
        foreign = client.patch(
            "/api/settings/assistant", json={"changes": {"hud.meter_hz": 5}}, headers={"origin": "https://evil.example"}
        )
        assert foreign.status_code == 403


def test_onion_links_go_to_the_portal(cfg_file):
    settings = load_settings(cfg_file)
    app = create_app(settings, wake_loop=_FakeLoop())
    with TestClient(app) as client:
        settings.commands["pawn"] = {}
        assert client.get("/tor", params={"url": "http://abc.onion/"}, follow_redirects=False).status_code == 503
        settings.commands["pawn"] = {"server_url": "https://pawn.lan/"}
        res = client.get("/tor", params={"url": "http://abc.onion/a?x=1&y=#2"}, follow_redirects=False)
        assert res.status_code == 307
        assert res.headers["location"] == (
            "https://pawn.lan/portal/#/browser?profile=tor&url=http%3A%2F%2Fabc.onion%2Fa%3Fx%3D1%26y%3D%232"
        )
        for bad in ("https://e.example/", "javascript:alert(1)//x.onion", "https://e.example/x.onion", ""):
            assert client.get("/tor", params={"url": bad}, follow_redirects=False).status_code == 400
