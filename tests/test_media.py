"""Library playback (media plugin): fast path, resolve, queue, device commands, progress."""

from __future__ import annotations

import io
import json
import time
from pathlib import Path
from typing import Any

import pytest

from pawn_assistant.commands import CommandContext, CommandRegistry, CommandRouter
from pawn_assistant.commands.builtin.media import MediaCommand, target_for
from pawn_assistant.commands.builtin.media.player import MediaPlayer, parse_seek
from pawn_assistant.commands.builtin.pawn.client import iter_sse

CONTRACTS = Path(__file__).parent / "contracts"


class FakeClient:
    """DeviceClient stand-in: canned resolve answers, recorded progress."""

    def __init__(self, resolved: dict[str, Any] | None = None) -> None:
        self.resolved = resolved or {"say": "", "queue": [], "pending": [], "items": [], "what": ""}
        self.resolves: list[tuple[dict, str]] = []
        self.progress: list[tuple[str, float, str]] = []

    def media_resolve(self, target: dict, *, lang: str = "it", narrate: bool = True) -> dict:
        self.resolves.append((target, lang))
        return self.resolved

    def media_progress(self, item_id: str, position_s: float, state: str, **_: Any) -> dict:
        self.progress.append((item_id, position_s, state))
        return {}

    def media_url(self, url: str) -> str:
        return f"http://pawn:8000{url}" if url.startswith("/") else url


class FakeMediaPlayer:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.queue: list[dict] = []
        self.index = -1
        self.paused = False
        self.position = 0.0
        self.duration = 0.0
        self.binary = "mpv"
        self.running = False

    def available(self, _binary: str = "mpv") -> bool:
        return True

    @property
    def current(self):
        return self.queue[self.index] if 0 <= self.index < len(self.queue) else None

    @property
    def has_queue(self) -> bool:
        return self.current is not None

    @property
    def remaining(self):
        return self.queue[self.index + 1 :]

    def load(self, tracks, *, mode="replace", volume=70.0):
        self.calls.append(("load", [t["url"] for t in tracks], mode))
        if mode == "append" and self.has_queue:
            self.queue.extend(tracks)
        else:
            self.queue, self.index, self.running = list(tracks), 0, True

    def next(self):
        self.calls.append(("next",))
        if self.index + 1 >= len(self.queue):
            return False
        self.index += 1
        return True

    def prev(self):
        self.calls.append(("prev",))
        return True

    def pause(self):
        self.paused = True
        self.calls.append(("pause",))

    def resume(self):
        self.paused = False
        self.calls.append(("resume",))

    def seek(self, raw):
        parse_seek(raw)
        self.calls.append(("seek", raw))

    def clear(self):
        self.queue, self.index, self.running = [], -1, False
        self.calls.append(("clear",))

    def stop(self):
        self.running = False

    def ramp_to(self, v, ms=300):
        self.calls.append(("ramp", v))

    def set_volume(self, v):
        self.calls.append(("set_volume", v))


QUEUE = [
    {"item_id": "a1", "title": "So What", "kind": "audio", "url": "/v1/media/a1?exp=1&sig=x", "seconds": 562.0},
    {"item_id": "b2", "title": "Freddie", "kind": "audio", "url": "/v1/media/b2?exp=1&sig=y", "seconds": 589.0},
]


@pytest.fixture
def env(monkeypatch):
    reg = CommandRegistry(
        config={"device": {"start_threads": False}, "disabled": ["recorder"]},
        entry_points=False,
        state_path=None,
    )
    ctx = CommandContext()
    events: list = []
    ctx.ui.emit = events.append
    router = CommandRouter(ctx=ctx, registry=reg)
    media = reg.get("media")
    assert isinstance(media, MediaCommand)
    media.player = FakeMediaPlayer()
    media.spawn = lambda fn: fn()  # progress posts inline
    media._ensure_progress_thread = lambda: None  # no ticking thread in tests
    client = FakeClient({"say": "Riproduco Jazz: 2 brani, 19 minuti.", "queue": QUEUE, "pending": [], "items": [], "what": "jazz"})
    reg.get("device").client = client
    yield router, media, client, events
    reg.shutdown()


# ------------------------------------------------------------------ fast path


@pytest.mark.parametrize(
    "text,intent,slots",
    [
        ("Riproduci la collezione Jazz", "media.play", {"what": "collection", "name": "jazz"}),
        ("fammi ascoltare l'ultimo articolo", "media.play", {"what": "latest", "kind": "article"}),
        ("play my latest article", "media.play", {"what": "latest", "kind": "article"}),
        ("metti la mia musica", "media.play", {"what": "music"}),
        ("play my music", "media.play", {"what": "music"}),
        ("ascolta la coda di ascolto", "media.play", {"what": "listen"}),
        ("play the article about quantum computing", "media.play", {"what": "query", "name": "quantum computing", "kind": "article"}),
        ("metti in pausa", "media.pause", {}),
        ("riprendi", "media.resume", {}),
        ("prossimo brano", "media.next", {}),
        ("previous track", "media.prev", {}),
        ("ferma la riproduzione", "media.stop", {}),
        ("cosa sta suonando?", "media.now", {}),
        ("avanti di trenta secondi", "media.seek", {"seconds": "+30"}),
        ("go back 15 seconds", "media.seek", {"seconds": "-15"}),
    ],
)
def test_fast_path(env, text, intent, slots) -> None:
    router, *_ = env
    res = router.classify(text)
    assert (res.intent, res.slots, res.source) == (intent, slots, "fastpath")


@pytest.mark.parametrize("text", ["metti la musica", "metti radio deejay", "accendi la radio", "metti un po' di musica"])
def test_radio_keeps_its_phrases(env, text) -> None:
    router, *_ = env
    assert router.classify(text).intent == "radio.play"


def test_target_for() -> None:
    assert target_for("ultima canzone") == {"latest": True, "kind": "audio"}
    assert target_for("playlist relax") == {"collection": "relax"}
    assert target_for("virgin radio") is None


def test_media_fixtures_route(env) -> None:
    router, *_ = env
    for line in (CONTRACTS / "utterances" / "media.fixtures").read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        lang, text, want = (p.strip() for p in line.split("|")[:3])
        router.ctx.lang = lang
        got = router.classify(text).intent
        assert got == (want if want != "-" else "unknown"), f"{text!r} → {got}"


# ------------------------------------------------------------------ playback


def test_play_resolves_and_starts_the_queue(env) -> None:
    router, media, client, events = env
    res = router.handle("riproduci la collezione jazz")
    assert res.reply == "Riproduco Jazz: 2 brani, 19 minuti."
    assert client.resolves == [({"collection": "jazz"}, "it")]
    assert media.player.calls[0] == (
        "load",
        ["http://pawn:8000/v1/media/a1?exp=1&sig=x", "http://pawn:8000/v1/media/b2?exp=1&sig=y"],
        "replace",
    )
    assert router.ctx.last_active == "media"
    assert media.is_active()


def test_transport_and_progress(env) -> None:
    router, media, client, _ = env
    router.handle("riproduci la collezione jazz")
    media.player.position = 42.0
    assert router.handle("pausa").reply == "In pausa."
    assert client.progress[-1] == ("a1", 42.0, "paused")
    router.handle("riprendi")
    assert ("resume",) in media.player.calls
    router.handle("prossimo")
    assert media.player.current["item_id"] == "b2"
    assert router.handle("cosa sta suonando").reply.startswith("Stai ascoltando Freddie")
    assert router.handle("prossimo").reply == "Era l'ultimo."
    assert not media.is_active()


def test_generic_stop_ends_playback(env) -> None:
    router, media, client, _ = env
    router.handle("riproduci la collezione jazz")
    router.handle("stop")
    assert not media.is_active()
    assert client.progress[-1][2] == "stopped"


def test_nothing_found_hands_off_to_pawn(env, monkeypatch) -> None:
    router, media, client, _ = env
    client.resolved = {"say": "Non ho trovato niente da riprodurre per opera.", "queue": [], "pending": [], "items": [], "what": "opera"}
    pawn = router.registry.get("pawn")
    asked: list[str] = []
    monkeypatch.setattr(pawn, "ask", lambda text, ctx: asked.append(text) or "Ho trovato due articoli sull'opera…")
    res = router.handle("riproduci la collezione opera")
    assert asked == ["riproduci la collezione opera"]
    assert res.reply.startswith("Ho trovato")
    monkeypatch.setattr(pawn, "ask", lambda text, ctx: None)  # server down
    assert router.handle("riproduci la collezione opera").reply.startswith("Non ho trovato")


def test_pending_narration_is_said(env) -> None:
    router, media, client, _ = env
    client.resolved = {"say": "PQC non è ancora narrato…", "queue": [], "pending": [{"item_id": "c3", "title": "PQC"}], "items": [], "what": "latest"}
    assert router.handle("play my latest article").reply == "PQC non è ancora narrato…"
    assert not media.player.calls


def test_radio_and_media_do_not_overlap(env) -> None:
    router, media, client, _ = env
    radio = router.registry.get("radio")

    class P:
        running = True

        def stop(self):
            self.running = False

        def available(self, _b="mpv"):
            return True

        def ramp_to(self, *a, **k):
            pass

    radio.player = P()
    router.handle("riproduci la collezione jazz")
    assert radio.player.running is False


# ------------------------------------------------------------------ device commands


def test_device_media_commands_from_the_golden_stream(env) -> None:
    router, media, client, _ = env
    dev = router.registry.get("device")
    assert "media_play" in dev.capabilities() and "media_control" in dev.capabilities()
    cases = json.loads((CONTRACTS / "voice" / "cases.json").read_text(encoding="utf-8"))
    lines = iter(io.BytesIO((CONTRACTS / "voice" / cases["media_stream"]["file"]).read_bytes()).readline, b"")
    cmds = [c for ev, data in iter_sse(lines) if ev == "cmd" for c in data["commands"]]
    statuses = []
    for cmd in cmds:
        status, result, message = dev.execute(cmd["tool"], cmd["args"])
        statuses.append(status)
    assert statuses == ["ok", "ok", "ok", "ok"]
    loads = [c for c in media.player.calls if c[0] == "load"]
    assert [c[2] for c in loads] == ["replace", "append"]
    assert len(media.player.queue) == 3
    assert ("pause",) in media.player.calls and ("seek", "+30") in media.player.calls
    alerts = []
    while not router.ctx.alerts.empty():
        alerts.append(router.ctx.alerts.get().text)
    assert alerts == ["Riproduco Kind of Blue: 2 brani, 19 minuti.", "Narrazione pronta: PQC now."]


def test_media_control_without_queue_is_an_error(env) -> None:
    router, *_ = env
    dev = router.registry.get("device")
    assert dev.execute("media_control", {"op": "pause"})[0] == "error"
    assert dev.execute("media_control", {"op": "stop"})[0] == "ok"


# ------------------------------------------------------------------ mpv queue player


class RecordingPlayer(MediaPlayer):
    def __init__(self) -> None:
        self.sent: list = []
        self.events: list = []
        super().__init__(
            on_track=lambda t: self.events.append(("track", t["item_id"])),
            on_done=lambda t, p: self.events.append(("done", t["item_id"])),
            on_end=lambda: self.events.append(("end",)),
        )
        self.started: list = []

    def _send(self, payload):
        self.sent.append(payload["command"])

    def play(self, url, *, volume):
        self.started.append(url)

    def stop(self):
        self.sent.append(["<stop>"])


def test_queue_player_over_ipc() -> None:
    p = RecordingPlayer()
    p.load([{**QUEUE[0], "start_s": 61.5}, QUEUE[1]])
    assert p.started == [None]  # idle mpv; loads once the socket is up
    p._on_connected()
    assert ["set_property", "start", "61.5"] in p.sent
    assert ["loadfile", QUEUE[0]["url"], "replace"] in p.sent
    p._on_message({"event": "end-file", "reason": "stop"})  # our own replace: ignored
    assert p.events == [("track", "a1")]
    p._on_message({"event": "property-change", "name": "time-pos", "data": 12.5})
    assert p.position == 12.5
    p._on_message({"event": "end-file", "reason": "eof"})
    assert p.events[-2:] == [("done", "a1"), ("track", "b2")]
    assert ["set_property", "start", "none"] in p.sent
    p._connected = True
    p.load([QUEUE[0]], mode="append")
    assert len(p.queue) == 3
    p.index = 2
    p._on_message({"event": "end-file", "reason": "eof"})
    time.sleep(0.05)
    assert p.events[-1] == ("end",) and not p.has_queue
    assert parse_seek("+30") == (30.0, "relative") and parse_seek("90") == (90.0, "absolute")
