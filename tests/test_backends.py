"""Remote-first / local-fallback backends (pawn_assistant.backends)."""

from __future__ import annotations

import http.server
import json
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from pawn_assistant.backends import RemoteHub, make_asr, make_llm, make_tts
from pawn_assistant.backends.audio import FallbackASR, FallbackTTS, RemoteASR, RemoteTTS, _Local
from pawn_assistant.backends.breaker import CircuitBreaker
from pawn_assistant.backends.chain import RemoteGate
from pawn_assistant.backends.config import BackendSettings, parse_order
from pawn_assistant.backends.edge_client import EdgeClient, EdgeError
from pawn_assistant.backends.llm import FallbackLLM, LocalLLM, RemoteIntentLLM
from pawn_assistant.commands.base import SLOT_INT, Intent
from pawn_assistant.commands.llm import LLMParse, build_json_schema
from pawn_assistant.pipeline.asr import TranscriptResult

INTENTS = (
    Intent(name="time.now", description="current time", examples=("che ore sono",)),
    Intent(name="timer.set", description="start a timer", slots={"minutes": SLOT_INT}),
)


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class FakeClient:
    """EdgeClient stand-in: scripted results or an EdgeError per call."""

    server_url = "http://pawn.test"

    def __init__(self, *, fail: EdgeError | None = None) -> None:
        self.fail = fail
        self.calls: list[str] = []
        self.configured = True

    def _maybe_fail(self, name: str) -> None:
        self.calls.append(name)
        if self.fail is not None:
            raise self.fail

    def intent(self, system, text, schema, *, model=""):
        self._maybe_fail("intent")
        return {"content": {"intent": "timer.set", "minutes": 5}, "model": model or "ollama@gemma3:1b"}

    def phrase(self, messages, *, model="", **sampling):
        self._maybe_fail("phrase")
        yield "Ciao"
        yield " a te."

    def warm(self, parts):
        self._maybe_fail("warm")

    def speech(self, text, **kw):
        self._maybe_fail("speech")
        return b"\x01\x00" * 240

    def asr(self, wav, **kw):
        self._maybe_fail("asr")
        return {"text": " accendi la luce ", "model": "small"}


class FakeLocalLLM:
    def __init__(self) -> None:
        self.resident = False
        self.loads = 0
        self.warmups = 0
        self.hooks: list = []

    def load(self) -> None:
        self.loads += 1
        self.resident = True

    def warmup(self) -> None:
        self.warmups += 1
        self.load()

    def add_warmup(self, fn) -> None:
        self.hooks.append(fn)

    def set_intents(self, intents, *, warm=True) -> None:
        pass

    def parse(self, text):
        self.load()
        return LLMParse(intent="time.now", slots={}, infer_ms=1.0, raw='{"intent":"time.now"}')

    def stream_chat(self, messages, **kw):
        self.load()
        yield "locale"


def _gate(client, clock=None) -> RemoteGate:
    return RemoteGate(client, CircuitBreaker(clock or Clock()), down_unreachable_s=60, down_error_s=20)


def _llm(client, clock=None, standby=False):
    local = FakeLocalLLM()
    remote = RemoteIntentLLM(_gate(client, clock), intents=INTENTS, intent_model="ollama@gemma3:1b")
    return FallbackLLM([remote, LocalLLM(local)], local_standby=standby), remote, local


# ---------------------------------------------------------------------- breaker / config


def test_breaker_trip_expire_reset() -> None:
    clock = Clock()
    b = CircuitBreaker(clock)
    assert b.open("k") is None
    b.trip("k", "unreachable", 60)
    assert b.open("k") == "unreachable; retrying in 60 s"
    clock.t += 59.5
    assert "retrying in 1 s" in b.open("k")
    clock.t += 1
    assert b.open("k") is None
    b.trip("k", "x", 10)
    b.reset("k")
    assert b.open("k") is None


def test_parse_order_and_settings_fallbacks() -> None:
    assert parse_order(["local"]) == ("local",)
    assert parse_order("remote, local, bogus") == ("remote", "local")
    assert parse_order([]) == ("remote", "local")
    settings = SimpleNamespace(
        backends={"llm": ["local", "remote"], "models": {"intent": "ollama@gemma3:1b"}},
        commands={"pawn": {"server_url": "http://srv:8000/", "token": "tok"}},
        asr_language="it",
    )
    cfg = BackendSettings.from_settings(settings)
    assert cfg.server_url == "http://srv:8000"
    assert cfg.token == "tok"
    assert cfg.llm == ("local", "remote")
    assert cfg.phrase_model == "ollama@gemma3:1b"  # defaults to the intent model


def test_json_schema_mirrors_grammar() -> None:
    schema = build_json_schema(INTENTS)
    names = [b["properties"]["intent"]["const"] for b in schema["anyOf"]]
    assert names == ["time.now", "timer.set"]
    assert schema["anyOf"][1]["properties"]["minutes"]["type"] == "integer"
    assert schema["anyOf"][0]["additionalProperties"] is False


# ---------------------------------------------------------------------- LLM chain


def test_remote_ok_never_loads_local() -> None:
    client = FakeClient()
    llm, remote, local = _llm(client)
    assert llm.resident  # nothing to prefetch locally
    llm.warmup()
    res = llm.parse("metti un timer di 5 minuti")
    assert (res.intent, res.slots) == ("timer.set", {"minutes": 5})
    assert "".join(llm.stream_chat([{"role": "user", "content": "x"}], seed=3)) == "Ciao a te."
    assert local.loads == 0
    assert client.calls == ["warm", "intent", "phrase"]
    assert llm.chain.status.last_used == "remote"
    assert remote.last_model == "ollama@gemma3:1b"


def test_unreachable_falls_back_then_skips_then_retries() -> None:
    clock = Clock()
    client = FakeClient(fail=EdgeError("unreachable: refused", unreachable=True))
    llm, _remote, local = _llm(client, clock)
    assert llm.parse("che ore sono").intent == "time.now"
    assert local.loads == 1
    assert llm.chain.status.last_used == "local"
    # breaker open: the next turn makes no network call at all
    llm.parse("che ore sono")
    assert client.calls == ["intent"]
    assert not llm.remote_leads
    # after the 60 s cooldown the remote is tried again
    clock.t += 61
    client.fail = None
    assert llm.parse("timer 5").intent == "timer.set"
    assert client.calls == ["intent", "intent"]


def test_empty_remote_intent_falls_back_to_local() -> None:
    # A reasoning model that thought through its whole budget: no JSON at all.
    # That must not read as "unknown" (→ the agent hallucinates the action).
    client = FakeClient()
    client.intent = lambda *a, **k: {"content": "", "model": "ollama@gemma4:26b"}
    llm, _remote, local = _llm(client)
    assert llm.parse("riproduci bbc radio 2").intent == "time.now"  # the local answer
    assert local.loads == 1
    assert llm.chain.status.last_used == "local"
    assert "empty intent" in llm.chain.status.skipped[0]


def test_error_cooldown_is_shorter() -> None:
    clock = Clock()
    client = FakeClient(fail=EdgeError("HTTP 500", status=500))
    llm, *_ = _llm(client, clock)
    llm.parse("x")
    clock.t += 21
    assert llm.remote_leads


def test_stream_falls_back_only_before_first_token() -> None:
    client = FakeClient(fail=EdgeError("timeout"))
    llm, _r, local = _llm(client)
    assert "".join(llm.stream_chat([])) == "locale"
    assert local.loads == 1

    class MidStream(FakeClient):
        def phrase(self, messages, *, model="", **sampling):
            yield "Ciao"
            raise EdgeError("connection reset")

    llm2, _r2, local2 = _llm(MidStream())
    assert "".join(llm2.stream_chat([])) == "Ciao"
    assert local2.loads == 0


def test_warmup_failure_warms_local_and_standby_on_trip() -> None:
    client = FakeClient(fail=EdgeError("unreachable", unreachable=True))
    llm, _r, local = _llm(client)
    llm.warmup()
    assert local.warmups == 1

    llm2, _r2, local2 = _llm(FakeClient(fail=EdgeError("unreachable", unreachable=True)), standby=True)
    llm2.parse("x")
    # standby runs on a thread; the turn itself already loaded local
    assert local2.loads >= 1


def test_no_server_configured_is_local_only() -> None:
    client = FakeClient()
    client.configured = False
    llm, _r, _local = _llm(client)
    assert not llm.remote_leads
    assert not llm.resident  # → WakeLoop prefetches the local model as before
    assert llm.parse("x").intent == "time.now"
    assert client.calls == []


def test_make_llm_local_only_returns_plain_engine() -> None:
    from pawn_assistant.commands.llm import IntentLLM

    settings = SimpleNamespace(
        backends={"llm": ["local"]}, commands={}, asr_language="it", intent_model="qwen2.5-0.5b",
        intent_threads=2, intent_idle_unload_s=0,
    )
    assert isinstance(make_llm(settings, INTENTS), IntentLLM)
    settings.backends = {}
    assert isinstance(make_llm(settings, INTENTS), FallbackLLM)


# ---------------------------------------------------------------------- TTS / ASR


class FakeEngine:
    def __init__(self, result) -> None:
        self.result = result
        self.resident = False
        self.calls = 0

    def load(self) -> None:
        self.resident = True

    def unload(self) -> None:
        self.resident = False

    def synthesize(self, text):
        self.calls += 1
        self.load()
        return self.result

    def transcribe(self, audio, sample_rate=16_000):
        self.calls += 1
        self.load()
        return self.result


def test_tts_remote_then_local() -> None:
    from pawn_assistant.audio.tts import Speech

    client = FakeClient()
    piper = FakeEngine(Speech(b"\x00\x00", 22_050, 1.0))
    tts = FallbackTTS([RemoteTTS(_gate(client)), _Local(piper)])
    tts.load()  # prefetch is a no-op while the remote leads
    assert not piper.resident
    speech = tts.synthesize("ciao")
    assert speech.sample_rate == 24_000 and len(speech.pcm) == 480
    client.fail = EdgeError("unreachable", unreachable=True)
    assert tts.synthesize("ciao").sample_rate == 22_050
    assert piper.calls == 1
    assert tts.remote_parts() == []  # breaker open → nothing to warm remotely


def test_asr_remote_cleans_text_and_falls_back() -> None:
    client = FakeClient()
    whisper = FakeEngine(TranscriptResult("locale", 1000.0, 5.0))
    asr = FallbackASR([RemoteASR(_gate(client), language="it"), _Local(whisper)])
    audio = np.zeros(16_000, dtype=np.float32)
    res = asr.transcribe(audio, 16_000)
    assert res.text == "accendi la luce" and res.duration_ms == pytest.approx(1000.0)
    assert asr.remote_parts() == ["asr"]
    client.fail = EdgeError("HTTP 502", status=502)
    assert asr.transcribe(audio, 16_000).text == "locale"


def test_make_tts_and_asr_respect_order() -> None:
    from pawn_assistant.audio.tts import PiperTTS
    from pawn_assistant.pipeline.asr import WhisperASR

    settings = SimpleNamespace(
        backends={"tts": ["local"], "asr": ["local"]}, commands={}, asr_language="it", reply_language="it",
        tts_voice="it_IT-paola-medium", tts_length_scale=1.0, tts_volume=1.0, tts_idle_unload_s=0,
        tts_speaker_id=None, whisper_model="tiny", whisper_compute_type="int8", whisper_idle_unload_s=0,
        asr_initial_prompt="", asr_vad_filter=True,
    )
    assert isinstance(make_tts(settings), PiperTTS)
    assert isinstance(make_asr(settings), WhisperASR)
    settings.backends = {"server_url": "http://x"}
    hub = RemoteHub.from_settings(settings)
    assert isinstance(make_tts(settings, hub), FallbackTTS)
    assert isinstance(make_asr(settings, hub), FallbackASR)


# ---------------------------------------------------------------------- HTTP client


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def _body(self) -> bytes:
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def do_GET(self):
        if self.path == "/health":
            return self._json(200, {"status": "ok"})
        if self.path == "/v1/pawn/models":
            return self._json(200, {"default": "a@b", "models": [{"id": "a@b", "provider": "a"}]})
        return self._json(404, {"detail": "Not Found"})

    def do_POST(self):
        body = self._body()
        self.server.seen.append((self.path, self.headers.get("Authorization"), body))
        if self.path == "/v1/pawn/edge/intent":
            req = json.loads(body)
            return self._json(200, {"content": {"intent": "time.now"}, "model": req.get("model") or "x@y", "ms": 3})
        if self.path == "/v1/pawn/edge/phrase":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for chunk in ("Ci", "ao."):
                self.wfile.write(f"event: delta\ndata: {json.dumps({'text': chunk})}\n\n".encode())
            self.wfile.write(b'event: done\ndata: {"model": "x@y"}\n\n')
            return None
        if self.path == "/v1/pawn/edge/asr":
            return self._json(200, {"text": "ciao", "model": "small", "ms": 4})
        if self.path == "/v1/audio/speech":
            data = b"\x00\x01" * 10
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return None
        return self._json(404, {"detail": "Not Found"})

    def _json(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.seen = []
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv
    srv.shutdown()


def test_edge_client_roundtrip(server) -> None:
    c = EdgeClient(f"http://127.0.0.1:{server.server_address[1]}", "tok")
    assert c.health() >= 0
    assert c.models()["default"] == "a@b"
    out = c.intent("sys", "che ore sono", {"anyOf": []}, model="ollama@gemma3:1b")
    assert out == {"content": {"intent": "time.now"}, "model": "ollama@gemma3:1b", "ms": 3}
    assert "".join(c.phrase([{"role": "user", "content": "x"}], max_tokens=5)) == "Ciao."
    assert c.asr(b"RIFF", language="it", model="small")["text"] == "ciao"
    assert c.speech("ciao") == b"\x00\x01" * 10
    _path, auth, body = server.seen[0]
    assert auth == "Bearer tok" and json.loads(body)["schema"] == {"anyOf": []}
    asr_body = server.seen[2][2]
    assert b'name="model"' in asr_body and b'name="file"; filename="utt.wav"' in asr_body


def test_edge_client_errors(server) -> None:
    c = EdgeClient(f"http://127.0.0.1:{server.server_address[1]}")
    with pytest.raises(EdgeError) as missing:
        c.warm(["llm"])  # endpoint absent on this fake → older pawn-server
    assert missing.value.status == 404 and missing.value.unreachable
    dead = EdgeClient("http://127.0.0.1:9")
    with pytest.raises(EdgeError) as down:
        dead.health()
    assert down.value.unreachable
    with pytest.raises(EdgeError):
        EdgeClient("").health()


# ---------------------------------------------------------------------- per-role breakers


def test_model_error_trips_only_its_role_but_unreachable_trips_all() -> None:
    client = FakeClient()
    clock = Clock()
    breaker = CircuitBreaker(clock)
    gates = {
        role: RemoteGate(client, breaker, down_unreachable_s=60, down_error_s=20, role=role)
        for role in ("llm", "tts", "asr")
    }
    gates["llm"].failed(EdgeError("timeout: timed out"))
    assert gates["llm"].unavailable() is not None
    assert gates["tts"].unavailable() is None and gates["asr"].unavailable() is None
    gates["asr"].failed(EdgeError("unreachable: refused", unreachable=True))
    assert all(g.unavailable() is not None for g in gates.values())
    gates["tts"].ok()  # any success clears the server-wide trip
    assert gates["tts"].unavailable() is None and gates["asr"].unavailable() is None
    assert gates["llm"].unavailable() is not None  # its own model error still counts
    clock.t += 21
    assert gates["llm"].unavailable() is None


def test_hub_uses_one_gate_per_role_and_reports_down() -> None:
    hub = RemoteHub(BackendSettings(server_url="http://pawn", intent_model="a@x", phrase_model="a@y"), client=FakeClient())
    assert {g.role for g in hub.gates.values()} == {"llm", "tts", "asr"}
    assert hub.down() is None
    hub.gates["llm"].failed(EdgeError("HTTP 502"))
    assert hub.down().startswith("llm: HTTP 502")


def test_warm_async_names_the_models(monkeypatch) -> None:
    client = FakeClient()
    seen: list = []
    client.warm = lambda parts, **kw: seen.append((parts, kw))
    hub = RemoteHub(
        BackendSettings(server_url="http://pawn", intent_model="a@x", phrase_model="a@y", asr_model="base"),
        client=client,
    )
    started = []
    monkeypatch.setattr(threading, "Thread", lambda target, **_kw: SimpleNamespace(start=lambda: started.append(target())))
    hub.warm_async(["llm", "asr"])
    assert seen == [(["asr", "llm"], {"models": ["a@x", "a@y"], "asr_model": "base"})]


def test_warm_async_sends_the_reply_voice_with_tts(monkeypatch) -> None:
    client = FakeClient()
    seen: list = []
    client.warm = lambda parts, **kw: seen.append((parts, kw))
    hub = RemoteHub(BackendSettings(server_url="http://pawn", remote_voice="xtts:@Ana Florence"), client=client)
    monkeypatch.setattr(threading, "Thread", lambda target, **_kw: SimpleNamespace(start=target))
    hub.warm_async(["llm"])
    hub.warm_async(["tts", "asr"])
    assert "voice" not in seen[0][1]
    assert seen[1][1]["voice"] == "xtts:@Ana Florence"
