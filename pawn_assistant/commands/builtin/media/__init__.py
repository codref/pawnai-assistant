"""Library playback: play Pawn library audio (narrated articles, collections,
uploaded music and podcasts), streamed from pawn-server.

Direct commands go the fast path, with no model call on either side:

* "riproduci la collezione jazz", "play my latest article", "metti la mia
  musica", "ascolta la coda di ascolto" → ``POST /v1/devices/{id}/media/resolve``
  → the server's one-line ``say`` is spoken and the queue starts;
* "pausa", "riprendi", "prossimo", "precedente", "avanti di 30 secondi",
  "ferma la riproduzione", "cosa sta suonando" → local, server not needed.

Anything vaguer ("something about agents") goes to Pawn's conversation, whose
``media_play`` tool queues ``media_play`` on this device through the command
stream (the device plugin hands it to :meth:`MediaCommand.handle`). Articles
that need narrating first arrive the same way when ready.

Playback is mpv (see :mod:`.player`) with signed ``/v1/media/…`` URLs, ducked
while PAWN listens or talks; positions go back to the server so "play" later
resumes where you stopped. Protocol: pawnai ``docs/LIBRARY.md#voice-playback``.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Optional

from pawn_assistant.commands.base import SLOT_STR, Command, CommandContext, intent
from pawn_assistant.commands.builtin.media.player import MediaPlayer, Track
from pawn_assistant.commands.text import FastMatch, extract_duration

logger = logging.getLogger(__name__)

WIDGET = "media:main"
DUCK_STATES = {"AWAKE", "LISTEN", "HOLD", "BUSY", "THINK", "SPEAK"}

_PLAY = (
    r"(?:metti(?:mi)?|ascolta(?:re)?|ascoltiamo|fammi sentire|fammi ascoltare|riproduci"
    r"|fai partire|avvia|suona(?:mi)?|leggimi|play|put on|listen to|start)"
)
_ART = r"(?:(?:il|lo|la|i|gli|le|l|un|una|the|a)\s+)*"
_PLAY_RE = re.compile(rf"^{_PLAY}\s+{_ART}(?P<rest>.+)$")
_LATEST_RE = re.compile(
    r"^(?:mio\s+|my\s+)?(?:ultim[oa]|latest|last|most recent|newest)\s+"
    r"(?:(?P<what>articolo|articoli|article|articles|cosa salvata|thing i saved|narrazione|narration"
    r"|brano|canzone|track|song|podcast|episodio|episode))(?:\s+salvat[oa])?$"
)
_COLLECTION_RE = re.compile(
    r"^(?:mia\s+|my\s+)?(?:collezione|raccolta|playlist|album|collection)\s+(?:di\s+|del\s+|della\s+|of\s+)?(?P<name>.+)$"
)
_QUERY_RE = re.compile(
    r"^(?:mio\s+|my\s+)?(?:articolo|article|narrazione|narration|podcast)\s+"
    r"(?:su|sul|sulla|sugli|sulle|di|del|della|about|on)\s+(?P<q>.+)$"
)
# Plain "music" / "la musica" stays the radio's; "my music" is the library.
_MUSIC = {"mia musica", "musica mia", "mie canzoni", "miei brani", "my music", "my songs", "my tracks"}
_LISTEN = {
    "coda di ascolto",
    "coda d ascolto",
    "lista di ascolto",
    "cose da ascoltare",
    "listen queue",
    "listening queue",
    "reading queue",
    "my library",
    "libreria",
    "mia libreria",
    "library",
}
_PAUSE = {"pausa", "metti in pausa", "metti pausa", "pausa la musica", "pause", "pause it", "pause playback", "pause the music"}
_RESUME = {
    "riprendi",
    "riprendi la riproduzione",
    "riprendi la musica",
    "riprendi l ascolto",
    "continua la riproduzione",
    "continua ad ascoltare",
    "togli la pausa",
    "resume",
    "resume playback",
    "unpause",
    "keep playing",
}
_NEXT = {"prossimo", "prossimo brano", "prossima", "il prossimo", "successivo", "brano successivo", "salta", "salta questo",
         "next", "next track", "next one", "skip", "skip this", "skip it"}
_PREV = {"precedente", "brano precedente", "quello prima", "torna indietro", "indietro", "previous", "previous track",
         "go back", "back"}
_STOP = {"ferma la riproduzione", "stop playback", "stop playing", "ferma la lettura", "ferma l ascolto",
         "stop the playback", "basta ascoltare"}
_NOW = {"cosa sta suonando", "che cosa sta suonando", "cosa sto ascoltando", "che cosa sto ascoltando",
        "cosa stai riproducendo", "che brano e", "cos e questo", "whats playing", "what s playing", "what is playing",
        "what am i listening to", "what is this"}
_SEEK_RE = re.compile(r"^(?:vai\s+|salta\s+|skip\s+|go\s+|jump\s+)?(?P<dir>avanti|indietro|forward|back|ahead|backward)\s+(?:di\s+|by\s+)?(?P<amount>.+)$")


def target_for(rest: str) -> Optional[dict[str, Any]]:
    """Normalised words after the play verb → a resolve ``target`` (None = not ours)."""
    rest = rest.strip()
    if rest in _MUSIC:
        return {"shelf": "music"}
    if rest in _LISTEN:
        return {"shelf": "listen"}
    m = _LATEST_RE.match(rest)
    if m:
        what = m.group("what")
        kind = "audio" if what in ("brano", "canzone", "track", "song", "podcast", "episodio", "episode") else "article"
        return {"latest": True, "kind": kind}
    m = _COLLECTION_RE.match(rest)
    if m:
        return {"collection": m.group("name").strip()}
    m = _QUERY_RE.match(rest)
    if m:
        return {"query": m.group("q").strip(), "kind": "article"}
    return None


class MediaCommand(Command):
    name = "media"
    title = "Library playback"
    description = "Plays Pawn library audio (narrated articles, collections, music) streamed from pawn-server."
    order = 25  # before radio: "my music" / "collection …" are ours, stations stay radio's
    cancel_words = ("riproduzione", "playback", "articolo", "article", "brano", "track", "podcast", "collezione")
    cues = ("riproduzione", "riproduci", "brano", "canzone", "collezione", "playlist", "in pausa",
            "playback", "track", "song", "collection", "pause")

    def __init__(self) -> None:
        super().__init__()
        self.player = MediaPlayer(
            on_track=self._on_track, on_done=self._on_done, on_end=self._on_end, on_error=self._on_error
        )
        self.volume = 70.0
        self.duck_volume = 12.0
        self.duck_ramp_ms = 300.0
        self.progress_interval_s = 15.0
        self.default_target: dict[str, Any] = {}
        self._ducked = False
        self._stop_evt = threading.Event()
        self._progress_thread: Optional[threading.Thread] = None
        self._last_report = 0.0
        # Progress posts must not block the voice loop (tests run them inline).
        self.spawn: Any = lambda fn: threading.Thread(target=fn, name="pawn-media-progress", daemon=True).start()

    # ------------------------------------------------------------------ setup

    def configure(self, cfg: dict[str, Any]) -> None:
        super().configure(cfg)
        self.volume = float(cfg.get("volume", self.volume))
        self.duck_volume = float(cfg.get("duck_volume", self.duck_volume))
        self.duck_ramp_ms = float(cfg.get("duck_ramp_ms", self.duck_ramp_ms))
        self.progress_interval_s = float(cfg.get("progress_interval_s", self.progress_interval_s))
        default = str(cfg.get("default_target") or "").strip()
        self.default_target = {"shelf": default} if default in ("listen", "music", "unread") else {}
        if cfg.get("mpv"):
            self.player.binary = str(cfg["mpv"])

    def setup(self, ctx: CommandContext) -> None:
        saved = self.state_get("volume")
        if isinstance(saved, (int, float)):
            self.volume = float(saved)

    def available(self) -> bool:
        return self.player.available(self.player.binary)

    def client(self) -> Any:
        """The device plugin's ``DeviceClient`` (None when not registered)."""
        reg = self.ctx.registry if self.ctx else None
        device = reg.get("device") if reg is not None else None
        return getattr(device, "client", None)

    # ------------------------------------------------------------------ matching

    def fast_match(self, norm: str) -> Optional[FastMatch]:
        if norm in _PAUSE:
            return FastMatch("media.pause", {}, 1.0)
        if norm in _RESUME:
            return FastMatch("media.resume", {}, 1.0)
        if norm in _NEXT:
            return FastMatch("media.next", {}, 1.0)
        if norm in _PREV:
            return FastMatch("media.prev", {}, 1.0)
        if norm in _STOP:
            return FastMatch("media.stop", {}, 1.0)
        if norm in _NOW:
            return FastMatch("media.now", {}, 1.0)
        m = _SEEK_RE.match(norm)
        if m:
            dur = extract_duration(m.group("amount"))
            seconds = int(dur.get("seconds") or 0)
            if seconds > 0:
                sign = "-" if m.group("dir") in ("indietro", "back", "backward") else "+"
                return FastMatch("media.seek", {"seconds": f"{sign}{seconds}"}, 1.0)
        m = _PLAY_RE.match(norm)
        if m:
            target = target_for(m.group("rest"))
            if target is not None:
                return FastMatch("media.play", self._slots(target), 1.0)
        return None

    @staticmethod
    def _slots(target: dict[str, Any]) -> dict[str, Any]:
        if target.get("latest"):
            return {"what": "latest", "kind": target.get("kind", "")}
        if target.get("shelf"):
            return {"what": target["shelf"]}
        if target.get("collection"):
            return {"what": "collection", "name": target["collection"]}
        if target.get("query"):
            return {"what": "query", "name": target["query"], "kind": target.get("kind", "")}
        return {}

    @staticmethod
    def target_from_slots(slots: dict[str, Any]) -> dict[str, Any]:
        what = str(slots.get("what") or "").strip().lower()
        name = str(slots.get("name") or "").strip()
        kind = str(slots.get("kind") or "").strip().lower()
        target: dict[str, Any] = {}
        if what == "latest":
            target = {"latest": True}
        elif what in ("music", "listen", "unread"):
            target = {"shelf": what}
        elif what == "collection" and name:
            target = {"collection": name}
        elif name:
            target = {"query": name}
        if kind in ("article", "audio"):
            target["kind"] = kind
        return target

    # ------------------------------------------------------------------ intents

    @intent(
        "media.play",
        "the user wants to listen to something from their Pawn library: the latest saved article, "
        "a collection/playlist/album, their own music, the listen queue, or an article about a topic",
        slots={"what": SLOT_STR, "name": SLOT_STR, "kind": SLOT_STR},
        examples=("metti la mia musica", "play my latest article", "riproduci la collezione jazz"),
        fewshot=(
            ("fammi ascoltare l'ultimo articolo", {"what": "latest", "kind": "article"}),
            ("riproduci la playlist relax", {"what": "collection", "name": "relax"}),
            ("play the article about quantum computing", {"what": "query", "name": "quantum computing"}),
            ("metti la mia musica", {"what": "music"}),
        ),
        phrase=False,
    )
    def play(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        if not self.available():
            return ctx.t("Serve mpv per riprodurre.", "I need mpv to play audio.")
        client = self.client()
        if client is None:
            return ctx.t(
                "Questo assistente non è collegato a Pawn.", "This assistant isn't linked to Pawn."
            )
        target = self.target_from_slots(slots) or dict(self.default_target)
        try:
            got = client.media_resolve(target, lang=ctx.lang)
        except Exception as exc:  # noqa: BLE001 — server down / rejected
            logger.warning("media: resolve failed: %s", exc)
            return ctx.t("Non riesco a raggiungere Pawn.", "I can't reach Pawn.")
        queue = [self._absolute(client, t) for t in got.get("queue") or []]
        if queue:
            self.start(queue, mode="replace")
            return str(got.get("say") or "")
        if got.get("pending"):
            return str(got.get("say") or "")
        # Nothing matched a direct command: let Pawn's conversation search for it.
        handed = self._ask_pawn(ctx)
        return handed if handed is not None else str(got.get("say") or "")

    @intent("media.pause", "the user wants to pause what is playing", examples=("metti in pausa", "pause"), phrase=False)
    def pause(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        if not self.player.has_queue:
            return ctx.t("Non c'è niente in riproduzione.", "Nothing is playing.")
        self.player.pause()
        self._report("paused")
        self._widget({"status": "paused"})
        return ctx.t("In pausa.", "Paused.")

    @intent("media.resume", "the user wants to resume paused playback", examples=("riprendi", "resume"), phrase=False)
    def resume(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        if not self.player.has_queue:
            return self.play({}, ctx)  # nothing loaded: resume where the server says we were
        self.player.resume()
        self.mark_active()
        self._widget({"status": "playing"})
        return ctx.t("Riprendo.", "Resuming.")

    @intent("media.next", "the user wants the next track or item", examples=("prossimo", "next track"), phrase=False)
    def next_track(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        if not self.player.has_queue:
            return ctx.t("Non c'è niente in riproduzione.", "Nothing is playing.")
        self._report("stopped")
        if not self.player.next():
            self._halt()
            return ctx.t("Era l'ultimo.", "That was the last one.")
        return ""  # the track title is on the HUD; silence is better than chatter

    @intent("media.prev", "the user wants the previous track or to restart this one", examples=("precedente", "previous track"), phrase=False)
    def prev_track(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        if not self.player.has_queue:
            return ctx.t("Non c'è niente in riproduzione.", "Nothing is playing.")
        self._report("stopped")
        self.player.prev()
        return ""

    @intent(
        "media.seek",
        "the user wants to jump forward or back in what is playing",
        slots={"seconds": SLOT_STR},
        examples=("avanti di trenta secondi", "skip forward 30 seconds"),
        phrase=False,
    )
    def seek(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        if not self.player.has_queue:
            return ctx.t("Non c'è niente in riproduzione.", "Nothing is playing.")
        try:
            self.player.seek(str(slots.get("seconds") or ""))
        except ValueError:
            return ctx.t("Di quanto?", "By how much?")
        return ""

    @intent("media.stop", "the user wants to stop library playback", examples=("ferma la riproduzione", "stop playback"), phrase=False)
    def stop(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        if not self.player.has_queue:
            return ctx.t("Non c'è niente in riproduzione.", "Nothing is playing.")
        self._halt()
        return ctx.t("Fermato.", "Stopped.")

    @intent("media.now", "the user asks what is playing from the library", examples=("cosa sta suonando", "what's playing"), phrase=False)
    def now(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        track = self.player.current
        if track is None:
            return ctx.t("Non c'è niente in riproduzione.", "Nothing is playing.")
        title = str(track.get("title") or "")
        if track.get("artist"):
            return ctx.t(f"{title}, di {track['artist']}.", f"{title}, by {track['artist']}.")
        left = len(self.player.remaining)
        tail = ctx.t(f" Poi altri {left}.", f" {left} more after this.") if left else ""
        return ctx.t(f"Stai ascoltando {title}.", f"You're listening to {title}.") + tail

    # ------------------------------------------------------------------ server commands

    def handle(self, tool: str, args: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
        """``media_play`` / ``media_control`` from the device command stream."""
        if tool == "media_play":
            if not self.available():
                return "error", {}, "mpv is not installed"
            client = self.client()
            queue = [self._absolute(client, t) for t in args.get("queue") or [] if t.get("url")]
            if not queue:
                return "error", {}, "empty queue"
            mode = str(args.get("mode") or "replace")
            self.start(queue, mode=mode)
            say = str(args.get("say") or "").strip()
            if say and self.ctx is not None:
                self.ctx.announce(say, intent="media.play", beeps=0, command=self.name)
            return "ok", {"queued": len(queue), "mode": mode}, ""
        if tool == "media_control":
            op = str(args.get("op") or "")
            if not self.player.has_queue and op != "stop":
                return "error", {"op": op}, "nothing is playing"
            if op == "pause":
                self.player.pause()
                self._report("paused")
            elif op == "resume":
                self.player.resume()
            elif op == "next":
                self._report("stopped")
                if not self.player.next():
                    self._halt()
            elif op == "prev":
                self._report("stopped")
                self.player.prev()
            elif op == "seek":
                try:
                    self.player.seek(str(args.get("seconds") or ""))
                except ValueError:
                    return "error", {"op": op}, "bad seconds"
            elif op == "stop":
                self._halt()
            else:
                return "error", {"op": op}, f"unknown op {op}"
            return "ok", {"op": op}, ""
        return "error", {}, f"unsupported tool {tool}"

    # ------------------------------------------------------------------ playback

    @staticmethod
    def _absolute(client: Any, track: Track) -> Track:
        out = dict(track)
        url = str(out.get("url") or "")
        if client is not None and url.startswith("/"):
            out["url"] = client.media_url(url)
        return out

    def start(self, queue: list[Track], *, mode: str = "replace") -> None:
        if mode == "replace" and self.player.has_queue:
            self._report("stopped")
        self._yield_others()
        self.player.load(queue, mode=mode, volume=self._target_volume())
        self.mark_active()
        self._ensure_progress_thread()

    def _yield_others(self) -> None:
        """Library playback and the radio don't play over each other."""
        reg = self.ctx.registry if self.ctx else None
        radio = reg.get("radio") if reg is not None else None
        if radio is not None and radio.is_active() and self.ctx is not None:
            radio.on_cancel(self.ctx)

    def _halt(self) -> None:
        self._report("stopped")
        self.player.clear()
        self._stop_evt.set()
        if self.ctx is not None:
            self.ctx.ui.close(WIDGET)

    def _ask_pawn(self, ctx: CommandContext) -> Optional[str]:
        reg = ctx.registry
        pawn = reg.get("pawn") if reg is not None and reg.is_enabled("pawn") else None
        if pawn is None or not hasattr(pawn, "ask") or not ctx.utterance:
            return None
        try:
            return pawn.ask(ctx.utterance, ctx)
        except Exception:  # noqa: BLE001
            logger.exception("media: hand-off to pawn failed")
            return None

    # ------------------------------------------------------------------ progress

    def _report(self, state: str, track: Optional[Track] = None, position: Optional[float] = None) -> None:
        track = track or self.player.current
        client = self.client()
        if track is None or client is None or not track.get("item_id"):
            return
        pos = self.player.position if position is None else position
        seconds = self.player.duration or track.get("seconds")

        def send() -> None:
            try:
                client.media_progress(
                    str(track["item_id"]), pos, state, seconds=seconds, title=str(track.get("title") or "")
                )
            except Exception as exc:  # noqa: BLE001 — server down: the next report catches up
                logger.debug("media: progress failed: %s", exc)

        self._last_report = time.monotonic()
        self.spawn(send)

    def _ensure_progress_thread(self) -> None:
        self._stop_evt.clear()
        if self._progress_thread is not None and self._progress_thread.is_alive():
            return
        self._progress_thread = threading.Thread(target=self._progress_loop, name="pawn-media-tick", daemon=True)
        self._progress_thread.start()

    def _progress_loop(self) -> None:
        while not self._stop_evt.wait(max(1.0, self.progress_interval_s)):
            if not self.player.has_queue:
                return
            if not self.player.paused:
                self._report("playing")
                self._widget({"position": round(self.player.position), "duration": round(self.player.duration)})

    # ------------------------------------------------------------------ player callbacks

    def _on_track(self, track: Track) -> None:
        if self.ctx is None:
            return
        data = {
            "title": track.get("title") or "",
            "artist": track.get("artist") or "",
            "collection": track.get("collection") or "",
            "kind": track.get("kind") or "article",
            "position": round(float(track.get("start_s") or 0.0)),
            "duration": round(float(track.get("seconds") or 0.0)),
            "index": self.player.index + 1,
            "total": len(self.player.queue),
            "volume": round(self.volume),
            "ducked": self._ducked,
            "status": "playing",
        }
        self.ctx.ui.open(WIDGET, "media", command=self.name, title="LIBRARY", anchor="tl", data=data)
        self._report("playing", track, float(track.get("start_s") or 0.0))

    def _on_done(self, track: Track, position: float) -> None:
        self._report("finished", track, position)

    def _on_error(self, track: Track, reason: str) -> None:
        self._widget({"status": "error", "error": reason})

    def _on_end(self) -> None:
        self._stop_evt.set()
        if self.ctx is not None:
            self.ctx.ui.close(WIDGET)

    def _widget(self, data: dict[str, Any]) -> None:
        if self.ctx is not None and self.player.has_queue:
            self.ctx.ui.update(WIDGET, data)

    # ------------------------------------------------------------------ hooks

    def _target_volume(self) -> float:
        return self.duck_volume if self._ducked else self.volume

    def is_active(self) -> bool:
        return self.player.has_queue

    def on_cancel(self, ctx: CommandContext) -> Optional[str]:
        if not self.player.has_queue:
            return None
        self._halt()
        return ctx.t("Riproduzione fermata.", "Playback stopped.")

    def on_state(self, state: str) -> None:
        ducked = state in DUCK_STATES
        if ducked == self._ducked:
            return
        self._ducked = ducked
        if not self.player.running:
            return
        self.player.ramp_to(self._target_volume(), ms=80 if ducked else self.duck_ramp_ms)
        self._widget({"ducked": ducked})

    def on_ui_action(self, widget_id: str, action: str, data: dict[str, Any]) -> None:
        if action in ("stop", "close"):
            self._halt()
        elif action == "pause":
            self.player.pause()
            self._report("paused")
            self._widget({"status": "paused"})
        elif action in ("play", "resume"):
            self.player.resume()
            self._widget({"status": "playing"})
        elif action == "next":
            self._report("stopped")
            if not self.player.next():
                self._halt()
        elif action == "prev":
            self._report("stopped")
            self.player.prev()
        elif action == "set_volume":
            try:
                value = max(0.0, min(100.0, float(data.get("value"))))
            except (TypeError, ValueError):
                return
            self.volume = value
            self.state_set("volume", value)
            if not self._ducked:
                self.player.set_volume(value)
            self._widget({"volume": round(value)})

    def on_disable(self) -> None:
        if self.player.has_queue:
            self._halt()

    def shutdown(self) -> None:
        if self.player.has_queue:
            self._report("stopped")
        self._stop_evt.set()
        self.player.stop()
