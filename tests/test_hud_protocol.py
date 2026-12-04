"""HUD WebSocket protocol v2: meter gating, status split, v1 compatibility, Origin check."""

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from pawn_assistant.config import Settings
from pawn_assistant.pipeline.loop import State, WakeLoop
from pawn_assistant.server.app import create_app
from pawn_assistant.server.hub import Hub
from pawn_assistant.server.origin import allowed_origins, origin_allowed
from pawn_assistant.server.protocol import AudioRouteMessage, LanguageMessage, protocol_schema

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_FILE = ROOT / "contracts" / "hud-protocol.schema.json"


# --------------------------------------------------------------------- hub


class _WS:
    def __init__(self):
        self.out: list[dict] = []

    async def accept(self):
        pass

    async def send_text(self, data):
        self.out.append(json.loads(data))


class _Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def _meter(state="IDLE", **kw):
    return {"type": "meter", "rms_db": -50.0, "peak_db": -40.0, "wake_score": 0.01,
            "vad_prob": 0.0, "silence_ms": 0, "state": state, "since_ms": 0, **kw}


STATUS = {"type": "status", "wake_threshold": 0.5, "rss_mb": 180.0, "overruns": 0,
          "whisper_resident": False, "llm_resident": False, "tts_resident": False,
          "device_name": "mic", "sample_rate": 16000, "stream_rate": 48000}


def _hub():
    clock = _Clock()
    return Hub(idle_meter_hz=2.0, clock=clock), clock


def _run(coro):
    return asyncio.run(coro)


def _stream(hub, clock, client_ws, *, seconds, hz=20, state="IDLE"):
    async def go():
        for _ in range(int(seconds * hz)):
            await hub.publish(_meter(state))
            clock.t += 1.0 / hz
    _run(go())
    return [m for m in client_ws.out if m["type"] == "meter"]


def test_idle_slow_client_gets_idle_rate():
    hub, clock = _hub()
    ws = _WS()
    c = _run(hub.connect(ws))
    _run(hub.subscribe(c, {"type": "subscribe", "protocol": 2, "meter": "slow"}))
    meters = _stream(hub, clock, ws, seconds=5)
    assert 9 <= len(meters) <= 11  # 2 Hz


def test_awake_or_fast_client_gets_every_meter():
    hub, clock = _hub()
    slow, fast = _WS(), _WS()
    _run(hub.subscribe(_run(hub.connect(slow)), {"protocol": 2, "meter": "slow"}))
    _run(hub.subscribe(_run(hub.connect(fast)), {"protocol": 2, "meter": "fast"}))
    assert len(_stream(hub, clock, fast, seconds=1)) == 20
    slow.out.clear()
    assert len(_stream(hub, clock, slow, seconds=1, state="LISTEN")) == 20


def test_v2_gets_status_separately_and_lean_meter():
    hub, _ = _hub()
    ws = _WS()
    c = _run(hub.connect(ws))
    _run(hub.subscribe(c, {"protocol": 2}))
    _run(hub.publish(STATUS))
    _run(hub.publish(_meter()))
    kinds = [m["type"] for m in ws.out]
    assert kinds == ["status", "meter"]
    assert "device_name" not in ws.out[1]


def test_v1_client_gets_merged_meter_and_no_status():
    hub, _ = _hub()
    ws = _WS()
    _run(hub.connect(ws))  # never subscribes: protocol 1
    _run(hub.publish(STATUS))
    _run(hub.publish(_meter()))
    assert [m["type"] for m in ws.out] == ["meter"]
    m = ws.out[0]
    assert m["device_name"] == "mic" and m["wake_threshold"] == 0.5 and m["rms_db"] == -50.0


def test_upgrade_replays_current_status():
    hub, _ = _hub()
    ws = _WS()
    c = _run(hub.connect(ws))
    _run(hub.publish(STATUS))
    assert ws.out == []
    _run(hub.subscribe(c, {"type": "subscribe", "protocol": 2, "meter": "slow"}))
    assert ws.out == [STATUS]


def test_events_go_to_everyone():
    hub, _ = _hub()
    a, b = _WS(), _WS()
    _run(hub.subscribe(_run(hub.connect(a)), {"protocol": 2}))
    _run(hub.connect(b))
    _run(hub.publish({"type": "event", "name": "beep"}))
    assert a.out == b.out == [{"type": "event", "name": "beep"}]


def test_dead_client_is_dropped():
    hub, _ = _hub()

    class _Dead(_WS):
        async def send_text(self, data):
            raise RuntimeError("gone")

    _run(hub.connect(_Dead()))
    _run(hub.publish({"type": "event", "name": "beep"}))
    assert hub.clients == []


# --------------------------------------------------------------------- loop split


class _Capture:
    queue_depth = 1
    overruns = 0
    device_info = SimpleNamespace(name="mic", stream_rate=48000)


def _loop():
    loop = WakeLoop.__new__(WakeLoop)  # skip audio/model setup
    loop.settings = Settings(wake_threshold=0.5)
    loop.capture = _Capture()
    loop.asr = SimpleNamespace(resident=False)
    loop.llm = None
    loop.tts = None
    loop._state = State.IDLE
    loop._state_since = time.monotonic()
    loop._last_rms = loop._last_peak = -60.0
    loop._wake_score = loop._vad_prob = loop._silence_ms = 0.0
    loop._meter_interval = 0.0
    loop._next_meter = loop._next_status = 0.0
    loop._last_status = None
    loop._rss_cache = (0.0, -1.0)
    loop._process = SimpleNamespace(memory_info=lambda: SimpleNamespace(rss=200 * 1024 * 1024))
    loop.sent = []
    loop.on_meter = loop.sent.append
    return loop


def test_loop_sends_status_once_until_it_changes():
    loop = _loop()
    for _ in range(3):
        loop._next_status = 0.0  # ignore the 1 Hz cap: only "on change" is tested here
        loop._emit_meter()
    kinds = [m["type"] for m in loop.sent]
    assert kinds == ["meter", "status", "meter", "meter"]
    assert loop.sent[1]["rss_mb"] == 200.0
    loop.capture.overruns = 3
    loop._next_status = 0.0
    loop._emit_meter()
    assert [m["type"] for m in loop.sent[-2:]] == ["meter", "status"]


def test_loop_meter_has_only_fast_fields():
    m = _loop().meter_payload()
    assert set(m) == {"type", "rms_db", "peak_db", "wake_score", "vad_prob",
                      "silence_ms", "state", "since_ms", "queue_depth"}


def test_rss_is_cached():
    loop = _loop()
    calls = []

    def info():
        calls.append(1)
        return SimpleNamespace(rss=100 * 1024 * 1024)

    loop._process = SimpleNamespace(memory_info=info)
    for _ in range(20):
        loop._rss_mb()
    assert len(calls) == 1


# --------------------------------------------------------------------- origin


def test_origin_rules():
    allowed = allowed_origins("127.0.0.1", 8787, ["http://192.168.1.20:8787/"])
    assert origin_allowed(None, allowed)
    for ok in ("http://127.0.0.1:8787", "http://localhost:8787", "http://[::1]:8787",
               "HTTP://LOCALHOST:8787/", "http://192.168.1.20:8787"):
        assert origin_allowed(ok, allowed), ok
    for bad in ("https://evil.example", "http://localhost:5173", "null",
                "http://127.0.0.1:8788", "http://127.0.0.1.evil.example:8787"):
        assert not origin_allowed(bad, allowed), bad


def test_wildcard_bind_does_not_allow_any_host():
    allowed = allowed_origins("0.0.0.0", 8787)
    assert not origin_allowed("http://0.0.0.0:8787", allowed)
    assert origin_allowed("http://127.0.0.1:8787", allowed)


# --------------------------------------------------------------------- app


class _FakeLoop:
    def __init__(self):
        self.capture = SimpleNamespace(device_info=SimpleNamespace(name="mic"))
        self.gain = SimpleNamespace(state=lambda: None)
        self.commands = SimpleNamespace(describe=list, assets=lambda: {"js": [], "css": []})
        self.ctx = SimpleNamespace(ui=SimpleNamespace(snapshot=list))
        self.toggled = []
        self.language_mode = "auto"

    def language_state(self):
        return {"type": "language", "mode": self.language_mode, "current": "it", "allowed": ["it", "en"],
                "detected": None, "prob": 0.0, "kept": False}

    def audio_route_state(self, rescan=False):
        self.rescans = getattr(self, "rescans", 0) + bool(rescan)
        return {"type": "audio_route", "current": getattr(self, "route", "auto"), "pending": None,
                "routes": [{"id": "usb-Jabra-00", "label": "Jabra", "kind": "speakerphone",
                            "sink": "out", "source": "in"}], "error": None}

    def set_audio_route(self, rid):
        if rid not in ("auto", "usb-Jabra-00"):
            return False
        self.route = rid
        return True

    def set_language(self, mode):
        if mode not in ("auto", "it", "en"):
            return False
        self.language_mode = mode
        return True

    def start(self):
        pass

    def stop(self):
        pass

    def snapshot_status(self):
        return {"state": "IDLE"}

    def set_command_enabled(self, name, enabled):
        self.toggled.append((name, enabled))


@pytest.fixture
def client():
    fake = _FakeLoop()
    app = create_app(Settings(port=8787), wake_loop=fake)
    with TestClient(app) as tc:
        tc.fake = fake
        yield tc


def test_ws_hello_announces_protocol(client):
    with client.websocket_connect("/ws", headers={"origin": "http://127.0.0.1:8787"}) as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and hello["protocol"] == 2
        ws.send_json({"type": "subscribe", "protocol": 2, "meter": "fast"})
        ws.send_json({"type": "set_command", "name": "radio", "enabled": False})
        assert ws.receive_json()["type"] == "commands"
    hub = client.app.state.pawn["hub"]
    assert client.fake.toggled == [("radio", False)]
    assert hub.clients == []  # disconnected


def test_ws_set_language(client):
    with client.websocket_connect("/ws", headers={"origin": "http://127.0.0.1:8787"}) as ws:
        hello = ws.receive_json()
        assert hello["language"]["mode"] == "auto" and hello["language"]["allowed"] == ["it", "en"]
        LanguageMessage.model_validate(hello["language"])
        ws.send_json({"type": "set_language", "mode": "en"})
        # A refused mode answers this client with the unchanged state.
        ws.send_json({"type": "set_language", "mode": "klingon"})
        state = ws.receive_json()
        assert state["type"] == "language" and state["mode"] == "en"
    assert client.fake.language_mode == "en"


def test_ws_set_audio_route(client):
    with client.websocket_connect("/ws", headers={"origin": "http://127.0.0.1:8787"}) as ws:
        hello = ws.receive_json()
        AudioRouteMessage.model_validate(hello["audio_route"])
        assert hello["audio_route"]["routes"][0]["kind"] == "speakerphone"
        ws.send_json({"type": "set_audio_route", "id": "usb-Jabra-00"})
        # Unknown card: this client gets the unchanged state back.
        ws.send_json({"type": "set_audio_route", "id": "usb-Gone-00"})
        state = ws.receive_json()
        assert state["type"] == "audio_route" and state["current"] == "usb-Jabra-00"
        ws.send_json({"type": "set_audio_route", "id": None})  # rescan, broadcast
        assert ws.receive_json()["type"] == "audio_route"
    assert client.fake.route == "usb-Jabra-00" and client.fake.rescans == 1


def test_ws_from_foreign_origin_is_refused(client):
    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect(
        "/ws", headers={"origin": "https://evil.example"}
    ) as ws:
        ws.receive_json()
    assert exc.value.code == 1008
    assert client.fake.toggled == []


def test_post_from_foreign_origin_is_refused(client):
    r = client.post("/anything", headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    assert client.get("/health", headers={"origin": "https://evil.example"}).status_code == 200


# --------------------------------------------------------------------- schema


def test_schema_file_is_up_to_date():
    current = json.dumps(protocol_schema(), indent=2, ensure_ascii=False) + "\n"
    assert SCHEMA_FILE.read_text(encoding="utf-8") == current, (
        "HUD protocol changed: run `pawn-assistant protocol-schema -o contracts/hud-protocol.schema.json`"
    )


def test_schema_covers_subscribe_and_status():
    defs = protocol_schema()["$defs"]
    assert defs["SubscribeMessage"]["properties"]["meter"]["enum"] == ["slow", "fast"]
    assert "device_name" in defs["StatusMessage"]["properties"]
    assert "device_name" not in defs["MeterMessage"]["properties"]
