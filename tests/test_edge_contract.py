"""pawn-server edge contract (tests/contracts/edge, synced from pawnai — never edit there).

Serves the golden files from a local HTTP server and reads them back through
the real :class:`EdgeClient` and remote backends, so a protocol change on the
server breaks this test too.
"""

from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path
from typing import ClassVar

import numpy as np
import pytest

from pawn_assistant.backends.breaker import CircuitBreaker
from pawn_assistant.backends.chain import RemoteGate
from pawn_assistant.backends.edge_client import EdgeClient, EdgeError
from pawn_assistant.backends.llm import RemoteIntentLLM
from pawn_assistant.commands.base import SLOT_STR, Intent

EDGE = Path(__file__).parent / "contracts" / "edge"
CASES = json.loads((EDGE / "cases.json").read_text(encoding="utf-8"))
INTENT = json.loads((EDGE / "intent.json").read_text(encoding="utf-8"))
ASR = json.loads((EDGE / "asr.json").read_text(encoding="utf-8"))
WARM = json.loads((EDGE / "warm.json").read_text(encoding="utf-8"))


class _Handler(http.server.BaseHTTPRequestHandler):
    phrase_file = "phrase.sse"
    seen: ClassVar[list[tuple[str, bytes]]] = []

    def log_message(self, *a):  # quiet
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        type(self).seen.append((self.path, body))
        if self.path == "/v1/pawn/edge/intent":
            payload = json.loads(body)
            if payload.get("model") == "ollama@nope":
                return self._json(
                    INTENT["unknown_model"]["status"], {"detail": INTENT["unknown_model"]["detail"]}
                )
            return self._json(200, INTENT["response"])
        if self.path == "/v1/pawn/edge/phrase":
            data = (EDGE / type(self).phrase_file).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return None
        if self.path == "/v1/pawn/edge/asr":
            if b'name="languages"' in self.seen[-1][1]:
                return self._json(200, ASR["multilingual"]["response"])
            return self._json(200, ASR["response"])
        if self.path == "/v1/pawn/edge/warm":
            return self._json(200, WARM["response"])
        return self._json(404, {"detail": "Not Found"})

    def _json(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def client():
    _Handler.seen = []
    _Handler.phrase_file = "phrase.sse"
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield EdgeClient(f"http://127.0.0.1:{srv.server_address[1]}", "tok")
    finally:
        srv.shutdown()


def _remote(client: EdgeClient) -> RemoteIntentLLM:
    gate = RemoteGate(client, CircuitBreaker(), down_unreachable_s=60, down_error_s=20)
    intents = [
        Intent(name="lights_on", description="turn on the light", slots={"room": SLOT_STR}),
    ]
    return RemoteIntentLLM(gate, intents=intents, intent_model="ollama@gemma3:1b")


def test_intent_golden_parses(client) -> None:
    want = CASES["intent"]
    parse = _remote(client).parse(INTENT["request"]["text"])
    assert parse.intent == want["intent"]
    assert parse.slots == want["slots"]
    sent = json.loads(_Handler.seen[0][1])
    assert set(sent) == {"system", "text", "schema", "model"}
    assert sent["model"] == "ollama@gemma3:1b"


def test_intent_unknown_model_is_short_error(client) -> None:
    with pytest.raises(EdgeError) as err:
        client.intent("s", "t", {}, model="ollama@nope")
    assert err.value.status == 422 and not err.value.unreachable
    assert "ollama@gemma3:1b" in str(err.value)


@pytest.mark.parametrize("case", CASES["phrase"], ids=lambda c: c["file"])
def test_phrase_golden(client, case) -> None:
    _Handler.phrase_file = case["file"]
    stream = client.phrase(
        [{"role": "user", "content": "ok"}], model="ollama@gemma3:4b", max_tokens=40
    )
    if "error" in case:
        with pytest.raises(EdgeError, match=case["error"]):
            list(stream)
        return
    pieces = list(stream)
    assert pieces == case["pieces"]
    assert "".join(pieces) == case["text"]


def test_asr_and_warm_golden(client) -> None:
    out = client.asr(b"RIFF", language="it", prompt="luce", model="small")
    assert out == ASR["response"]
    body = _Handler.seen[-1][1]
    for name in ("file", "language", "prompt", "model"):
        assert f'name="{name}"'.encode() in body
    want = WARM["request"]
    client.warm(want["parts"], models=want["models"], asr_model=want["asr_model"])
    assert json.loads(_Handler.seen[-1][1]) == want


def test_asr_multilingual_golden(client) -> None:
    from pawn_assistant.backends.audio import RemoteASR
    from pawn_assistant.lang import LanguageSettings, LanguageTracker

    case = ASR["multilingual"]
    tracker = LanguageTracker(LanguageSettings(allowed=("it", "en", "fr"), default="it", explicit=True))
    prompts = case["form"]["prompts"]
    gate = RemoteGate(client, CircuitBreaker(), down_unreachable_s=60, down_error_s=20)
    asr = RemoteASR(gate, model="small", tracker=tracker, prompts=lambda c: prompts.get(c, ""))
    result = asr.transcribe(np.zeros(16000, dtype=np.float32))
    body = _Handler.seen[-1][1]
    assert b'name="languages"\r\n\r\nit,en,fr' in body
    assert b'name="language"\r\n' not in body and b'name="prompt"\r\n' not in body
    assert json.dumps(prompts, ensure_ascii=False).encode() in body
    assert (result.text, result.language) == (case["response"]["text"], "en")
    assert result.language_prob == case["response"]["language_prob"]


def test_remote_asr_backend_reads_text(client) -> None:
    from pawn_assistant.backends.audio import RemoteASR

    gate = RemoteGate(client, CircuitBreaker(), down_unreachable_s=60, down_error_s=20)
    result = RemoteASR(gate, model="small", language="it").transcribe(
        np.zeros(16000, dtype=np.float32)
    )
    assert result.text == ASR["response"]["text"]
