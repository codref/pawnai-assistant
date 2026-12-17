"""Turn journal: one JSON line per turn, so a bad turn can be explained later.

The loop feeds it the events it already emits (``transcript``, ``intent``,
``reply``, ``fault``) and closes the turn in ``_after_turn``. Each record
says what was heard, how it was routed and by which rule, what was said back
and how long it took. ``pawn-assistant turns`` prints them.

Records that are not turns of their own: a parked chunk (``kind: park``,
speech held for a listening conversation) and a spoken alert
(``kind: alert``).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

logger = logging.getLogger(__name__)

JOURNAL_NAME = "turns.jsonl"
# One rotation: turns.jsonl → turns.jsonl.1 past this size.
MAX_BYTES = 4 * 1024 * 1024


class TurnJournal:
    def __init__(
        self,
        directory: Path,
        *,
        state: Optional[Callable[[], dict[str, Any]]] = None,
        max_bytes: int = MAX_BYTES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.path = Path(directory) / JOURNAL_NAME
        self.state = state or (lambda: {})
        self.max_bytes = max_bytes
        self.clock = clock
        self._lock = threading.Lock()
        self._turn: Optional[dict[str, Any]] = None
        self._t0 = 0.0

    # ----------------------------------------------------------------- events

    def observe(self, ev: dict[str, Any]) -> None:
        """One loop event. Never raises."""
        try:
            self._observe(ev)
        except Exception:  # noqa: BLE001
            logger.exception("turn journal: event %r", ev.get("name"))

    def _observe(self, ev: dict[str, Any]) -> None:
        name = ev.get("name")
        with self._lock:
            if name == "transcript":
                if ev.get("parked"):
                    self._write({"kind": "park", "heard": ev.get("text", ""), **self._safe_state()})
                    return
                if self._turn is not None:
                    self._flush("superseded")
                self._t0 = self.clock()
                self._turn = {
                    "kind": "turn",
                    "start": ev.get("source") or ev.get("reason") or "voice",
                    "heard": ev.get("text", ""),
                    "audio_ms": ev.get("duration_ms"),
                    "asr_ms": ev.get("infer_ms"),
                    "chunks": ev.get("chunks"),
                    "language": ev.get("language"),
                    "before": self._safe_state(),
                }
                if ev.get("end"):
                    self._turn["listen"] = ev["end"]  # why the mic closed (silence / cap / window)
                return
            if name == "intent":
                turn = self._open()
                turn["intent"] = ev.get("intent")
                turn["source"] = ev.get("source")
                turn["rule"] = ev.get("rule") or ""
                if ev.get("slots"):
                    turn["slots"] = ev.get("slots")
                turn["route_ms"] = ev.get("parse_ms")
                return
            if name == "reply":
                kind = ev.get("kind") or "reply"
                if kind == "alert" or self._turn is None:
                    self._write({"kind": "alert" if kind == "alert" else "say", "said": ev.get("text", "")})
                    return
                turn = self._turn
                if "first_reply_ms" not in turn:
                    turn["first_reply_ms"] = round((self.clock() - self._t0) * 1000.0)
                turn["said"] = ev.get("text", "")
                return
            if name == "fault":
                turn = self._open()
                turn.setdefault("faults", []).append(ev.get("message", ""))
                return

    def begin(self, start: str, heard: str) -> None:
        """A turn with no transcript event of its own (held speech released)."""
        try:
            with self._lock:
                if self._turn is not None:
                    self._flush("superseded")
                self._t0 = self.clock()
                self._turn = {"kind": "turn", "start": start, "heard": heard, "before": self._safe_state()}
        except Exception:  # noqa: BLE001
            logger.exception("turn journal: begin")

    def _open(self) -> dict[str, Any]:
        """The open turn; one without a transcript (a typed or internal turn) is started here."""
        if self._turn is None:
            self._t0 = self.clock()
            self._turn = {"kind": "turn", "start": "internal", "heard": "", "before": self._safe_state()}
        return self._turn

    def end_turn(self, how: str = "") -> None:
        """The loop finished the turn (``_after_turn``)."""
        try:
            with self._lock:
                if self._turn is not None:
                    self._flush(how)
        except Exception:  # noqa: BLE001
            logger.exception("turn journal: end_turn")

    def note(self, what: str, **data: Any) -> None:
        """A state change worth a line of its own (listen mode, floor timeout)."""
        try:
            with self._lock:
                self._write({"kind": "note", "what": what, **data, **self._safe_state()})
        except Exception:  # noqa: BLE001
            logger.exception("turn journal: note")

    # ---------------------------------------------------------------- writing

    def _flush(self, how: str) -> None:
        turn, self._turn = self._turn, None
        assert turn is not None
        turn["total_ms"] = round((self.clock() - self._t0) * 1000.0)
        turn["after"] = self._safe_state()
        if how:
            turn["end"] = how
        self._write(turn)
        logger.info(
            "turn: %r → %s via %s/%s → %r",
            turn.get("heard", ""), turn.get("intent"), turn.get("source"), turn.get("rule"),
            turn.get("said", ""),
        )

    def _safe_state(self) -> dict[str, Any]:
        try:
            return dict(self.state() or {})
        except Exception:  # noqa: BLE001
            return {}

    def _write(self, record: dict[str, Any]) -> None:
        record = {"at": datetime.now().isoformat(timespec="seconds"), **record}
        record = {k: v for k, v in record.items() if v is not None}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > self.max_bytes:
                self.path.replace(self.path.with_name(self.path.name + ".1"))
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            logger.exception("turn journal: cannot write %s", self.path)


def read_records(path: Path, last: int = 20) -> list[dict[str, Any]]:
    """The last ``last`` records (older rotation included when needed)."""
    out: list[dict[str, Any]] = []
    for p in (Path(str(path) + ".1"), Path(path)):
        if p.exists():
            out.extend(_parse(p))
    return out[-last:] if last > 0 else out


def _parse(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except ValueError:
                continue


def format_record(rec: dict[str, Any], *, full: bool = False) -> str:
    """One record as a few readable lines."""

    def cut(text: str, n: int = 160) -> str:
        text = (text or "").replace("\n", " ")
        return text if full or len(text) <= n else text[: n - 1] + "…"

    at = str(rec.get("at", ""))[11:19]
    kind = rec.get("kind")
    if kind == "park":
        return f"{at}  park   {cut(rec.get('heard', ''))!r}"
    if kind in ("alert", "say"):
        return f"{at}  {kind:<6} → {cut(rec.get('said', ''))!r}"
    if kind == "note":
        extra = {k: v for k, v in rec.items() if k not in ("at", "kind", "what")}
        return f"{at}  note   {rec.get('what')} {extra}"
    before, after = rec.get("before") or {}, rec.get("after") or {}
    words = len((rec.get("heard") or "").split())
    head = f"{at}  turn   [{rec.get('start')}] {words}w"
    if rec.get("audio_ms"):
        head += f" {float(rec['audio_ms']) / 1000:.1f}s audio"
    if rec.get("chunks"):
        head += f" {rec['chunks']} chunks"
    lines = [head, f"         heard: {cut(rec.get('heard', ''))!r}"]
    route = f"{rec.get('intent')} via {rec.get('source')}"
    if rec.get("rule"):
        route += f" ({rec['rule']})"
    if rec.get("slots"):
        route += f" {rec['slots']}"
    lines.append(f"         route: {route}")
    lines.append(f"         said:  {cut(rec.get('said', ''))!r}")
    timing = f"total {rec.get('total_ms')} ms"
    if rec.get("first_reply_ms") is not None:
        timing += f", first reply {rec['first_reply_ms']} ms"
    if rec.get("asr_ms"):
        timing += f", asr {round(float(rec['asr_ms']))} ms"
    state = ""
    if before != after:
        state = f"  state {before} → {after}"
    elif before:
        state = f"  state {before}"
    lines.append(f"         {timing}{state}")
    listen = rec.get("listen")
    if listen:
        lines.append(
            f"         mic:   closed on {listen.get('end')} after {listen.get('listen_ms', 0) / 1000:.1f}s"
            f" (voice {listen.get('voice_ms')} ms, loud {listen.get('loud_ms')} ms,"
            f" blips {listen.get('blips')}, vad gain {listen.get('gain_db', 0):+.1f} dB)"
        )
    for fault in rec.get("faults") or ():
        lines.append(f"         FAULT: {fault}")
    if rec.get("end"):
        lines.append(f"         end: {rec['end']}")
    return "\n".join(lines)
