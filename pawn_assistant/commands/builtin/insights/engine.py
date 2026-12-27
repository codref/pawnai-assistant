"""Live insights for one take at a time: audio in, topics and cards out.

``feed`` runs on the recorder's writer thread and only collects samples. A
worker thread turns 20-30 s pieces into text and asks pawn-server about once a
minute (``POST /v1/pawn/live/insights``), one request at a time. When it cannot
keep up it drops the oldest audio: the recording itself is never affected.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
import uuid
from typing import Any, Callable, Optional

import numpy as np

from pawn_assistant.backends.edge_client import EdgeError

logger = logging.getLogger(__name__)

PIECE_MIN_S = 20.0  # cut at the first quiet moment after this…
PIECE_MAX_S = 30.0  # …and here at the latest
TAIL_MIN_S = 2.0
QUIET_RMS = 200.0  # int16, about -44 dBFS
BACKLOG = 6  # pieces waiting for a slow server; older ones are dropped
MIN_WORDS = 25  # too little new speech: ask later
LAST_MIN_WORDS = 8
MAX_PENDING_CHARS = 12_000
RETRY_S = 30.0
MAX_TOPICS = 12

_END = object()


class _Take:
    def __init__(self, event_id: str, started: float) -> None:
        self.event_id = event_id
        self.started = started
        self.pieces: queue.Queue = queue.Queue()
        self.paused = False
        self.state = "starting"
        self.error = ""
        self.summary = ""
        self.text = ""  # said since the last answer
        self.topics: list[str] = []  # current first
        self.all_topics: list[str] = []  # every one, for the recap
        self.cards: list[dict[str, Any]] = []  # on screen, oldest first
        self.waiting: list[dict[str, Any]] = []  # over the rate limit for now
        self.shown_at: list[float] = []
        self.texts: list[str] = []  # everything ever proposed: never again
        self.asked = started
        # Open piece (writer thread only).
        self.blocks: list[np.ndarray] = []
        self.count = 0
        self.rate = 0


class InsightsEngine:
    def __init__(
        self,
        *,
        transcribe: Callable[[np.ndarray, int], str],
        ask: Callable[[dict[str, Any]], dict[str, Any]],
        on_change: Callable[[dict[str, Any]], None],
        interval_s: float = 60.0,
        max_per_min: int = 1,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.transcribe = transcribe
        self.ask = ask
        self.on_change = on_change
        self.interval_s = interval_s
        self.max_per_min = max_per_min
        self.clock = clock
        self._take: Optional[_Take] = None
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ the take

    def start(self, *, event_id: str = "", paused: bool = False) -> None:
        take = _Take(event_id, self.clock())
        take.paused = paused
        with self._lock:
            self._take = take
        threading.Thread(target=self._run, args=(take,), name="pawn-insights", daemon=True).start()

    def finish(self) -> None:
        """The take ended: use what is left, then show the recap."""
        take = self._take
        if take is None or take.state in ("finishing", "recap", "unsupported"):
            return
        self._cut(take, minimum=TAIL_MIN_S)
        take.state = "finishing"
        take.pieces.put(_END)
        self._publish(take)

    def drop(self) -> None:
        """Forget the take (module switched off, process exit)."""
        with self._lock:
            take, self._take = self._take, None
        if take is not None:
            take.pieces.put(_END)

    def pause(self, on: bool) -> None:
        take = self._take
        if take is None or take.state in ("finishing", "recap"):
            return
        take.paused = on
        self._publish(take)

    def set_event(self, event_id: str) -> None:
        if self._take is not None:
            self._take.event_id = event_id

    @property
    def running(self) -> bool:
        take = self._take
        return take is not None and take.state != "recap"

    # ------------------------------------------------------------------ audio (writer thread)

    def feed(self, samples: np.ndarray, rate: int) -> None:
        take = self._take
        if take is None or take.paused or take.state in ("finishing", "recap", "unsupported") or not len(samples):
            return
        if take.rate and take.rate != rate:
            self._cut(take, minimum=TAIL_MIN_S)
        take.rate = rate
        take.blocks.append(np.array(samples, dtype=np.int16))
        take.count += len(samples)
        seconds = take.count / rate
        if seconds < PIECE_MIN_S:
            return
        if seconds >= PIECE_MAX_S or float(np.sqrt(np.mean(np.square(samples, dtype=np.float64)))) < QUIET_RMS:
            self._cut(take)

    def _cut(self, take: _Take, *, minimum: float = 0.0) -> None:
        blocks, take.blocks = take.blocks, []
        count, take.count = take.count, 0
        if not blocks or count < minimum * take.rate:
            return
        while take.pieces.qsize() >= BACKLOG:
            try:
                take.pieces.get_nowait()
            except queue.Empty:
                break
            logger.info("insights: skipped a piece, transcription is behind")
        take.pieces.put((np.concatenate(blocks), take.rate))

    # ------------------------------------------------------------------ worker

    def _run(self, take: _Take) -> None:
        try:
            if self._connect(take):
                self._follow(take)
        except Exception:
            logger.exception("insights stopped")
            take.state, take.error = "offline", "stopped after an error"
            self._publish(take)

    def _live(self, take: _Take) -> bool:
        return self._take is take

    def _connect(self, take: _Take) -> bool:
        """Is the endpoint there? An empty request is refused (422) without a model call."""
        while self._live(take) and take.state != "finishing":
            try:
                self.ask({"text": ""})
            except EdgeError as exc:
                if exc.status == 422:
                    break
                if exc.status in (401, 403, 404, 405, 501):
                    logger.info("insights not available on this server: %s", exc)
                    take.state, take.error = "unsupported", str(exc)
                    self._publish(take)
                    return False
                take.state, take.error = "offline", str(exc)
                self._publish(take)
                self._idle(take, RETRY_S)
                continue
            break
        if not self._live(take):
            return False
        if take.state != "finishing":
            take.state, take.error = "listening", ""
            self._publish(take)
        return True

    def _idle(self, take: _Take, seconds: float) -> None:
        end = self.clock() + seconds
        while self._live(take) and take.state != "finishing" and self.clock() < end:
            time.sleep(0.1)

    def _follow(self, take: _Take) -> None:
        ended = False
        while self._live(take) and not ended:
            try:
                item = take.pieces.get(timeout=1.0)
            except queue.Empty:
                item = None
            if item is _END:
                ended = True
            elif item is not None:
                self._hear(take, *item)
            if not self._live(take):
                return
            words = len(take.text.split())
            due = self.clock() - take.asked >= self.interval_s and words >= MIN_WORDS
            if (due and not take.paused and take.pieces.empty()) or (ended and words >= LAST_MIN_WORDS):
                self._think(take)
            self._release(take, everything=ended)
        if self._live(take):
            take.state = "recap"
            self._publish(take)

    def _hear(self, take: _Take, samples: np.ndarray, rate: int) -> None:
        try:
            said = self.transcribe(samples, rate)
        except Exception as exc:  # noqa: BLE001 - a lost piece only means fewer cards
            logger.warning("insights: transcription failed: %s", exc)
            self._trouble(take, f"no transcription: {exc}")
            return
        if take.state == "offline":
            take.state, take.error = "listening", ""
            self._publish(take)
        if said:
            take.text = f"{take.text} {said}".strip()[-MAX_PENDING_CHARS:]

    def _think(self, take: _Take) -> None:
        take.asked = self.clock()
        text = take.text
        try:
            out = self.ask({
                "text": text, "summary": take.summary, "shown": take.texts[-20:], "event_id": take.event_id,
            })
        except EdgeError as exc:  # the text stays for the next round
            logger.warning("insights: %s", exc)
            self._trouble(take, str(exc))
            return
        with self._lock:
            take.text = take.text[len(text):].strip()
            take.summary = str(out.get("summary") or take.summary)
            topics = [str(t) for t in out.get("topics") or [] if t]
            take.topics = topics or take.topics
            known = {t.lower() for t in take.all_topics}
            take.all_topics += [t for t in topics if t.lower() not in known]
            del take.all_topics[MAX_TOPICS:]
            for card in out.get("cards") or []:
                if not isinstance(card, dict) or not card.get("text"):
                    continue
                take.texts.append(str(card["text"]))
                take.waiting.append({
                    "id": uuid.uuid4().hex[:8], "kind": str(card.get("kind") or "affirmation"),
                    "text": str(card["text"]), "why": str(card.get("why") or ""),
                    "quote": str(card.get("quote") or ""), "at_s": round(self.clock() - take.started),
                    "pinned": False,
                })
            take.error = ""
            if take.state == "offline":
                take.state = "listening"
        self._publish(take)

    def _trouble(self, take: _Take, error: str) -> None:
        take.error = error
        if take.state == "listening":
            take.state = "offline"
        self._publish(take)

    def _release(self, take: _Take, *, everything: bool = False) -> None:
        """Move waiting cards to the screen, at most ``max_per_min`` a minute."""
        now = self.clock()
        with self._lock:
            take.shown_at = [t for t in take.shown_at if now - t < 60.0]
            room = len(take.waiting) if everything else max(0, self.max_per_min - len(take.shown_at))
            ready, take.waiting = take.waiting[:room], take.waiting[room:]
            take.cards += ready
            take.shown_at += [now] * len(ready)
        if ready:
            self._publish(take)

    # ------------------------------------------------------------------ cards

    def card(self, card_id: str) -> Optional[dict[str, Any]]:
        take = self._take
        return next((c for c in take.cards if c["id"] == card_id), None) if take is not None else None

    def pin(self, card_id: str) -> None:
        card = self.card(card_id)
        if card is not None:
            card["pinned"] = True
            self._publish(self._take)

    def dismiss(self, card_id: str) -> None:
        take = self._take
        if take is None:
            return
        with self._lock:
            take.cards = [c for c in take.cards if c["id"] != card_id]
        self._publish(take)

    # ------------------------------------------------------------------ view

    def view(self) -> dict[str, Any]:
        take = self._take
        if take is None:
            return {"state": "idle", "topics": [], "cards": [], "summary": "", "error": ""}
        with self._lock:
            state = "paused" if take.paused and take.state in ("starting", "listening", "offline") else take.state
            return {
                "state": state,
                "topics": list(take.all_topics if take.state == "recap" else take.topics),
                "cards": [dict(c) for c in take.cards],
                "summary": take.summary,
                "error": take.error,
            }

    def _publish(self, take: Optional[_Take]) -> None:
        if take is not None and self._live(take):
            self.on_change(self.view())


__all__ = ["InsightsEngine"]
