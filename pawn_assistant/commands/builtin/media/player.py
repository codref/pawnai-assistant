"""mpv as a queue player for Pawn library audio (narrations, music, podcasts).

One idle mpv process; tracks are loaded one at a time over JSON IPC so each
can start at its own resume point (``start`` is set before ``loadfile``).
The queue lives here, not in mpv's playlist: next/prev/append and "where was
I" stay simple and testable.

Callbacks (all from the IPC thread; keep them short):

* ``on_track(track)``: a track started;
* ``on_done(track, position_s)``: a track played to its end;
* ``on_end()``: the queue ran out (the player then stops);
* ``on_error(track, reason)``: mpv could not play a track (it is skipped).
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Optional

from pawn_assistant.commands.builtin.radio.player import MpvPlayer

logger = logging.getLogger(__name__)

Track = dict[str, Any]

_OBS_TIME, _OBS_PAUSE, _OBS_DURATION = 2, 3, 4


def parse_seek(raw: str) -> tuple[float, str]:
    """``"+30"`` / ``"-15"`` → relative, ``"90"`` → absolute (seconds)."""
    text = str(raw).strip()
    value = float(text)
    return value, ("relative" if text[:1] in "+-" else "absolute")


class MediaPlayer(MpvPlayer):
    def __init__(
        self,
        *,
        on_track: Optional[Callable[[Track], None]] = None,
        on_done: Optional[Callable[[Track, float], None]] = None,
        on_end: Optional[Callable[[], None]] = None,
        on_error: Optional[Callable[[Track, str], None]] = None,
        binary: str = "mpv",
    ) -> None:
        super().__init__(binary=binary, sock_tag="media", on_exit=self._exited)
        self.on_track = on_track or (lambda _t: None)
        self.on_done = on_done or (lambda _t, _p: None)
        self.on_end = on_end or (lambda: None)
        self.on_error = on_error or (lambda _t, _r: None)
        self.queue: list[Track] = []
        self.index = -1
        self.paused = False
        self.position = 0.0
        self.duration = 0.0
        self._connected = False
        self._qlock = threading.RLock()

    # ------------------------------------------------------------------ state

    @property
    def current(self) -> Optional[Track]:
        with self._qlock:
            if 0 <= self.index < len(self.queue):
                return self.queue[self.index]
            return None

    @property
    def has_queue(self) -> bool:
        return self.current is not None

    @property
    def remaining(self) -> list[Track]:
        with self._qlock:
            return list(self.queue[self.index + 1 :]) if self.index >= 0 else []

    # ------------------------------------------------------------------ queue

    def load(self, tracks: list[Track], *, mode: str = "replace", volume: float = 70.0) -> None:
        """Play ``tracks`` now (``replace``) or after the current queue (``append``)."""
        if not tracks:
            return
        with self._qlock:
            if mode == "append" and self.has_queue:
                self.queue.extend(tracks)
                return
            self.queue = list(tracks)
            self.index = 0
            self.paused = False
            self.position = 0.0
        if self.running and self._connected:
            self._load_current()
        else:
            self._connected = False
            self.play(None, volume=volume)  # idle mpv; _on_connected loads track 0

    def _load_current(self) -> None:
        track = self.current
        if track is None:
            return
        start = float(track.get("start_s") or 0.0)
        self.position = start
        self.duration = float(track.get("seconds") or 0.0)
        self.paused = False
        self._send({"command": ["set_property", "start", f"{start:.1f}" if start > 1 else "none"]})
        self._send({"command": ["set_property", "pause", False]})
        self._send({"command": ["loadfile", str(track["url"]), "replace"]})
        try:
            self.on_track(track)
        except Exception:  # noqa: BLE001
            logger.exception("media: on_track failed")

    def next(self) -> bool:
        """Skip to the next track. False when there is none (the player stops)."""
        with self._qlock:
            if self.index + 1 >= len(self.queue):
                return False
            self.index += 1
        self._load_current()
        return True

    def prev(self) -> bool:
        """Restart the track when past its first seconds, else go back one."""
        with self._qlock:
            if self.position > 5.0 or self.index <= 0:
                restart = True
            else:
                restart = False
                self.index -= 1
        if restart:
            self.seek("0")
            return True
        self.current["start_s"] = 0.0  # type: ignore[index]
        self._load_current()
        return True

    def pause(self) -> None:
        self.paused = True
        self._send({"command": ["set_property", "pause", True]})

    def resume(self) -> None:
        self.paused = False
        self._send({"command": ["set_property", "pause", False]})

    def seek(self, raw: str) -> None:
        value, how = parse_seek(raw)
        self._send({"command": ["seek", value, how]})

    def clear(self) -> None:
        with self._qlock:
            self.queue, self.index = [], -1
            self.paused = False
        self._connected = False
        self.stop()

    # ------------------------------------------------------------------ mpv hooks

    def _on_connected(self) -> None:
        self._connected = True
        for oid, prop in ((_OBS_TIME, "time-pos"), (_OBS_PAUSE, "pause"), (_OBS_DURATION, "duration")):
            self._send({"command": ["observe_property", oid, prop]})
        self._load_current()

    def _on_message(self, msg: dict[str, Any]) -> None:
        event = msg.get("event")
        if event == "property-change":
            name, data = msg.get("name"), msg.get("data")
            if name == "time-pos" and isinstance(data, (int, float)):
                self.position = float(data)
            elif name == "duration" and isinstance(data, (int, float)) and data > 0:
                self.duration = float(data)
            elif name == "pause" and isinstance(data, bool):
                self.paused = data
            return
        if event != "end-file":
            return
        reason = str(msg.get("reason") or "")
        track = self.current
        if track is None or reason in ("stop", "redirect", "quit"):
            return  # replaced by our own loadfile / shutting down
        if reason == "error":
            logger.warning("media: cannot play %s: %s", track.get("title"), msg.get("file_error"))
            self._safe(self.on_error, track, str(msg.get("file_error") or "error"))
        else:
            self._safe(self.on_done, track, self.duration or self.position)
        if not self.next():
            with self._qlock:
                self.queue, self.index = [], -1
            self._safe(self.on_end)
            threading.Thread(target=self.stop, name="pawn-media-stop", daemon=True).start()

    def _exited(self, reason: str) -> None:
        self._connected = False
        if self.has_queue:
            logger.warning("media: mpv %s with tracks left", reason)
            with self._qlock:
                self.queue, self.index = [], -1
            self._safe(self.on_end)

    @staticmethod
    def _safe(fn: Callable[..., Any], *args: Any) -> None:
        try:
            fn(*args)
        except Exception:  # noqa: BLE001
            logger.exception("media callback failed")
