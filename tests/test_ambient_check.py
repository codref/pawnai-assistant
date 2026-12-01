"""Ambient coherence check (edge ASR + one LLM call) and the HUD relay's ambient events."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from pawn_assistant.commands.builtin.recorder.ambient_check import AmbientChecker, parse_verdict
from pawn_assistant.commands.builtin.recorder.relay import ambient_events, ambient_of, diff_events

TALK = " ".join(["parliamo del budget del prossimo trimestre e delle assunzioni"] * 4)


class FakeASR:
    def __init__(self, text: str = TALK) -> None:
        self.text = text
        self.calls = 0

    def transcribe(self, audio, sr):
        self.calls += 1
        return SimpleNamespace(text=self.text)


class Gate:
    def __init__(self, down: str | None = None) -> None:
        self.down = down
        self.failures: list = []

    def unavailable(self):
        return self.down

    def failed(self, exc):
        self.failures.append(exc)


class Hub:
    def __init__(self, content=None, exc: Exception | None = None, down: str | None = None) -> None:
        self.gates = {"llm": Gate(down)}
        self.cfg = SimpleNamespace(intent_model="m")
        self.calls: list = []
        content = content if content is not None else {"coherent": True, "title": "Budget Q1", "slug": "budget-q1", "reason": "meeting"}

        def intent(system, text, schema, model=""):
            self.calls.append((text, model))
            if exc:
                raise exc
            return {"content": content}

        self.client = SimpleNamespace(intent=intent)


class ChatLLM:
    def __init__(self, raw: str) -> None:
        self.raw = raw
        self.calls: list = []

    def stream_chat(self, messages, **kw):
        self.calls.append((messages, kw))
        yield from [self.raw[:10], self.raw[10:]]


AUDIO = np.zeros(16000 * 95, dtype=np.float32)


def test_remote_intent_verdict_and_pieces():
    asr, hub = FakeASR(), Hub()
    out = AmbientChecker(asr=asr, remote=hub)(AUDIO, 16000)
    assert out["coherent"] is True and out["slug"] == "budget-q1"
    assert asr.calls == 4  # 95 s in 30 s pieces (last piece 5 s)
    assert hub.calls and hub.calls[0][1] == "m"


def test_too_few_words_rejected_without_llm():
    hub = Hub()
    out = AmbientChecker(asr=FakeASR("ciao"), remote=hub)(AUDIO, 16000)
    assert out["coherent"] is False and hub.calls == []


def test_falls_back_to_chat_when_edge_fails():
    hub = Hub(exc=RuntimeError("502"))
    llm = ChatLLM('Sure: {"coherent": false, "title": "", "slug": "", "reason": "tv show"} ok')
    out = AmbientChecker(asr=FakeASR(), remote=hub, llm=llm)(AUDIO, 16000)
    assert out["coherent"] is False and out["reason"] == "tv show"
    assert hub.gates["llm"].failures and llm.calls
    assert llm.calls[0][1]["temperature"] == 0.0


def test_skips_edge_when_gate_down():
    hub = Hub(down="breaker open")
    llm = ChatLLM('{"coherent": true, "title": "t", "slug": "t", "reason": "r"}')
    out = AmbientChecker(asr=FakeASR(), remote=hub, llm=llm)(AUDIO, 16000)
    assert out["coherent"] is True and hub.calls == []


def test_undecided_without_backends():
    assert AmbientChecker()(AUDIO, 16000)["coherent"] is None
    assert AmbientChecker(asr=FakeASR())(AUDIO, 16000)["coherent"] is None


def test_parse_verdict():
    assert parse_verdict('x {"coherent": true, "title": "A"} y')["title"] == "A"
    assert parse_verdict({"coherent": "yes"}) is None
    assert parse_verdict("no json") is None


def _snap(cands, current=None, enabled=True):
    return {
        "recording": False,
        "chunks": [],
        "ambient": {"enabled": enabled, "paused": None, "error": None, "checker": True,
                    "current": current, "candidates": cands},
    }


def test_relay_ambient_events_and_status():
    a = {"id": "c1", "state": "listening", "label": None, "speech_s": 10.0, "closed": False}
    s0 = _snap([])
    s1 = _snap([a], current=a)
    s2 = _snap([{**a, "state": "promoted", "label": "amb-x", "title": "X"}])
    s3 = _snap([{**a, "state": "published", "label": "amb-x", "closed": True}])
    assert [e["name"] for e in ambient_events(s0, s1)] == ["ambient_opened"]
    ev = ambient_events(s1, s2)
    assert [e["name"] for e in ev] == ["ambient_promoted"] and ev[0]["label"] == "amb-x"
    assert [e["name"] for e in diff_events(s2, s3)] == ["ambient_published"]
    st = ambient_of(_snap([{**a, "state": "rejected", "closed": True}]))
    assert st["enabled"] and [c["id"] for c in st["kept"]] == ["c1"]
    st = ambient_of({"ambient": {"enabled": True, "source": "alsa_input.mic", "current": {
        **a, "state": "promoted", "closed": True, "closed_at": "2026-12-01T10:00:00+01:00", "close_reason": "cut"}}})
    assert st["source"] == "alsa_input.mic"
    assert st["current"]["close_reason"] == "cut" and st["current"]["closed_at"].startswith("2026-12-01")
    assert ambient_of({"recording": False}) is None


def test_model_prefers_explicit_then_server_background():
    hub = Hub()
    hub.client.models = lambda: {"default": "a", "background": "bg-model"}
    AmbientChecker(asr=FakeASR(), remote=hub)(AUDIO, 16000)
    assert hub.calls[-1][1] == "bg-model"
    AmbientChecker(asr=FakeASR(), remote=hub, model="explicit")(AUDIO, 16000)
    assert hub.calls[-1][1] == "explicit"


def test_empty_intent_falls_back_to_edge_phrase():
    hub = Hub(content="")
    seen = []

    def phrase(messages, model="", **kw):
        seen.append(model)
        yield '{"coherent": true, "title": "T", "slug": "t", "reason": "r"}'

    hub.client.phrase = phrase
    out = AmbientChecker(asr=FakeASR(), remote=hub)(AUDIO, 16000)
    assert out["coherent"] is True and seen == ["m"]
    assert hub.gates["llm"].failures == []  # empty content is not a server failure
