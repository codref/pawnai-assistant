"""Call briefings: a card before each call, with Join and Record on it.

pawn-server's planner sends ``call_brief`` ten minutes before a timed event
(pawnai ``docs/PLANNER.md`` "Call alerts"); the device link hands it over here.
The card shows the countdown, who and what, open commitments and the prep, and
PAWN says one sentence, unless a recording runs. **Record** names the session
after the event, links the two in the planner and gives live insights the
event's prep as context.

Voice: "che riunioni ho oggi?", "preparami per la prossima call".
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Optional

from pawn_assistant.commands.base import Command, CommandContext, intent

logger = logging.getLogger(__name__)

ALERT_INTENT = "calls.alert"
SNOOZE_S = 300.0
STALE_AFTER = timedelta(minutes=30)  # an event without an end leaves the screen
PREP_POLL_S = 10.0
PREP_WAIT_S = 300.0
LINK_TRIES = 3
SUGGEST_BEFORE = timedelta(minutes=30)
SUGGEST_AFTER = timedelta(minutes=30)


def parse_time(raw: Any) -> Optional[datetime]:
    """ISO time → aware datetime (naive ones are local). None without a clock part."""
    text = str(raw or "").strip()
    if "T" not in text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return None


def session_name(title: str, start: datetime) -> str:
    """``Product weekly 2026-12-28``: dated, because a take started with the name
    of an earlier session is added to that one, and weekly calls share a title."""
    clean = re.sub(r"[^\w\s.,&+()-]", " ", title)
    clean = " ".join(clean.split())[:60].strip() or "Call"
    return f"{clean} {start:%Y-%m-%d}"


def _names(people: list[str], ctx: CommandContext, limit: int = 3) -> str:
    """"Ada, Bob e Carla" from "Ada Lovelace <ada@…>" style attendees."""
    first = [re.sub(r"[<(].*$", "", p).strip().split("@")[0] for p in people]
    first = [p.split()[0] for p in first if p.split()]
    if not first:
        return ""
    if len(first) > limit:
        return ", ".join(first[:limit]) + ctx.t(f" e altri {len(first) - limit}", f" and {len(first) - limit} more")
    return first[0] if len(first) == 1 else ", ".join(first[:-1]) + ctx.t(" e ", " and ") + first[-1]


class CallsCommand(Command):
    name = "calls"
    title = "Call briefings"
    description = "A briefing before each planned call, with Join and Record."
    order = 86

    def __init__(self) -> None:
        super().__init__()
        self.now: Callable[[], datetime] = lambda: datetime.now().astimezone()
        self.sleep: Callable[[float], None] = time.sleep
        self.spawn: Callable[[Callable[[], Any]], None] = lambda fn: threading.Thread(
            target=fn, name="pawn-calls", daemon=True
        ).start()
        self._timers: dict[str, threading.Timer] = {}
        self._cached: tuple[float, list[dict[str, Any]]] = (-1e9, [])

    # ------------------------------------------------------------------ server

    @property
    def server(self) -> Any:
        """The Pawn plugin's client (planner routes need the shared token), or None."""
        reg = self.ctx.registry if self.ctx is not None else None
        client = getattr(reg.get("pawn"), "client", None) if reg is not None else None
        return client if client is not None and getattr(client, "configured", False) else None

    def events(self, *, max_age_s: float = 0.0) -> list[dict[str, Any]]:
        """Timed, live events of today and tomorrow, as briefs, in order. Raises PawnError."""
        stamp, rows = self._cached
        if time.monotonic() - stamp < max_age_s:
            return rows
        today = self.now().date()
        raw = self.server.events(today.isoformat(), (today + timedelta(days=1)).isoformat())
        rows = [b for b in map(self._brief_of, raw) if b is not None]
        rows.sort(key=lambda b: b["start"])
        self._cached = (time.monotonic(), rows)
        return rows

    @staticmethod
    def _brief_of(ev: dict[str, Any]) -> Optional[dict[str, Any]]:
        """A planner event in the shape ``call_brief`` has."""
        start, end = parse_time(ev.get("start")), parse_time(ev.get("end"))
        if start is None or ev.get("cancelled") or ev.get("all_day") or ev.get("my_response") == "declined":
            return None
        if end is not None and end - start >= timedelta(hours=23):
            return None
        return {
            "event_id": str(ev.get("id") or ""),
            "title": str(ev.get("title") or "Call"),
            "start": start.isoformat(),
            "end": end.isoformat() if end else "",
            "attendees": list(ev.get("attendees") or []),
            "topics": list(ev.get("topics") or []),
            "commitments": [],
            "prep": str(ev.get("prep") or ""),
            "join_url": str(ev.get("meeting_url") or ""),
            "session_id": str(ev.get("session_id") or ""),
        }

    def current(self) -> Optional[dict[str, Any]]:
        """The event to name a recording after: running now, or about to start."""
        if self.server is None:
            return None
        now = self.now()
        best = None
        for b in self.events(max_age_s=60.0):
            start = parse_time(b["start"])
            end = parse_time(b["end"]) or start + SUGGEST_AFTER
            if start - SUGGEST_BEFORE <= now <= end:
                best = b if best is None or start <= now else best  # the latest one running wins
        if best is None:
            return None
        return {
            "event_id": best["event_id"], "title": best["title"], "start": best["start"],
            "label": session_name(best["title"], parse_time(best["start"])),
        }

    # ------------------------------------------------------------------ the card

    def _wid(self, event_id: str) -> str:
        return self.widget_id(event_id or "next")

    def receive(self, args: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
        """``call_brief`` from pawn-server → (status, result, message)."""
        start = parse_time(args.get("start"))
        if start is None or not str(args.get("title") or "").strip():
            return "error", {}, "call_brief needs title and start"
        http = str(args.get("join_url") or "")
        brief = {
            "event_id": str(args.get("event_id") or ""),
            "title": str(args["title"]).strip(),
            "start": start.isoformat(),
            "end": str(args.get("end") or ""),
            "prep": str(args.get("prep") or ""),
            "join_url": http if re.match(r"^https?://", http) else "",
            **{k: [str(v) for v in args.get(k) or []] for k in ("attendees", "topics", "commitments")},
        }
        self.show(brief)
        spoken = self.speak(brief)
        return "ok", {"shown": True, "spoken": spoken}, ""

    def show(self, brief: dict[str, Any]) -> None:
        wid, start = self._wid(brief["event_id"]), parse_time(brief["start"])
        data = {
            **brief, "start_ms": round(start.timestamp() * 1000), "session": "", "error": "",
            "prep_state": "ready" if brief["prep"] else "",
        }
        self.ctx.ui.open(wid, "call-brief", command=self.name, title="NEXT CALL", anchor="tr", data=data)
        end = parse_time(brief["end"]) or start + STALE_AFTER
        self._later(wid, (end - self.now()).total_seconds(), lambda: self.ctx.ui.close(wid))

    def speak(self, brief: dict[str, Any]) -> bool:
        """One sentence, never into a recording."""
        ctx = self.ctx
        if not ctx.may_speak():
            return False
        ctx.announce(self.sentence(brief), intent=ALERT_INTENT, beeps=1, command=self.name)
        return True

    def sentence(self, brief: dict[str, Any]) -> str:
        ctx = self.ctx
        minutes = round((parse_time(brief["start"]) - self.now()).total_seconds() / 60)
        if minutes > 1:
            when = ctx.t(f"Tra {minutes} minuti", f"In {minutes} minutes")
        elif minutes >= 0:
            when = ctx.t("Tra un minuto", "In a minute")
        else:
            when = ctx.t("È già iniziata", "Already started")
        who = _names(brief["attendees"], ctx)
        tail = ctx.t(f", con {who}", f", with {who}") if who else ""
        return f"{when}: {brief['title']}{tail}."

    def _later(self, wid: str, seconds: float, fn: Callable[[], Any]) -> None:
        """One timer per card: closing it, or bringing it back after a snooze."""
        old = self._timers.pop(wid, None)
        if old is not None:
            old.cancel()
        timer = threading.Timer(max(1.0, seconds), fn)
        timer.daemon = True
        self._timers[wid] = timer
        timer.start()

    def shutdown(self) -> None:
        for timer in list(self._timers.values()):
            timer.cancel()
        self._timers.clear()

    def on_disable(self) -> None:
        for wid in list(self._timers):
            if self.ctx is not None:
                self.ctx.ui.close(wid)
        self.shutdown()

    # ------------------------------------------------------------------ actions

    def on_ui_action(self, widget_id: str, action: str, data: dict[str, Any]) -> None:
        if self.ctx is None:
            return
        brief = self.ctx.ui.data(widget_id)
        if not brief:
            return
        if action == "record":
            sink = data.get("sink")
            self.spawn(lambda: self._record_from(widget_id, brief, sink if isinstance(sink, str) else None))
        elif action == "snooze":
            self.ctx.ui.close(widget_id)
            self._later(widget_id, SNOOZE_S, lambda: self._again(brief))
        elif action == "prep":
            self.prepare(widget_id, brief["event_id"])
        elif action == "close":
            self.ctx.ui.close(widget_id)
            timer = self._timers.pop(widget_id, None)
            if timer is not None:
                timer.cancel()

    def _again(self, brief: dict[str, Any]) -> None:
        self.show(brief)
        self.speak(brief)

    def _record_from(self, wid: str, brief: dict[str, Any], sink: Optional[str]) -> None:
        from pawn_assistant.commands.builtin.recorder.client import RecorderError

        try:
            snap = self.record(
                brief["event_id"], session_name(brief["title"], parse_time(brief["start"])), sink=sink
            )
        except RecorderError as exc:
            logger.warning("calls: recording not started: %s", exc.message)
            self.ctx.ui.update(wid, {"error": exc.message})
            return
        self.ctx.ui.update(wid, {"session": str(snap.get("session_label") or ""), "error": ""})

    def record(
        self, event_id: str, label: Optional[str], *, sink: Optional[str] = None, device_id: Optional[int] = None
    ) -> dict[str, Any]:
        """Start a take for an event, or take the running one, and link the two.
        Raises ``RecorderError`` when the recorder refuses."""
        from pawn_assistant.commands.builtin.recorder.client import RecorderError

        reg = self.ctx.registry
        recorder, insights = reg.get("recorder"), reg.get("insights")
        link = getattr(insights, "link_event", lambda _id: None)
        link(event_id)  # before the take: insights start with it
        try:
            snap = recorder.client.start(label, sink, device_id)
        except RecorderError as exc:
            if exc.status != 409:
                link("")
                raise
            snap = recorder.client.status()  # already recording: that is this call
        session = str(snap.get("session_label") or snap.get("session_id") or label or "")
        if event_id and session:
            self.spawn(lambda: self._link(event_id, session))
        return snap

    def _link(self, event_id: str, session: str) -> None:
        """Tell the planner which session belongs to the event."""
        for attempt in range(1, LINK_TRIES + 1):
            try:
                if self.server is None:
                    raise RuntimeError("pawn-server is not configured")
                self.server.link_event(event_id, session)
                logger.info("calls: linked %s to event %s", session, event_id)
                return
            except Exception as exc:  # noqa: BLE001 - PawnError: down, or the event is gone
                logger.warning("calls: linking failed (%d/%d): %s", attempt, LINK_TRIES, exc)
                if attempt == LINK_TRIES:
                    self.ctx.ui.update(self._wid(event_id), {"error": f"recorded, but not linked to the event: {exc}"})
                    return
            self.sleep(5.0 * attempt)

    # ------------------------------------------------------------------ prep

    def prepare(self, wid: str, event_id: str) -> None:
        """Ask for the event's prep and put it on the card when it is written."""
        if self.ctx.ui.data(wid).get("prep_state") == "writing":
            return
        self.ctx.ui.update(wid, {"prep_state": "writing"})
        self.spawn(lambda: self._prepare(wid, event_id))

    def _prepare(self, wid: str, event_id: str) -> None:
        try:
            if self.server is None:
                raise RuntimeError("pawn-server is not configured")
            text = self._prep_of(event_id)
            if not text:  # nobody wrote it yet
                self.server.prepare_event(event_id)
            waited = 0.0
            while not text and waited < PREP_WAIT_S and self.ctx.ui.is_open(wid):
                self.sleep(PREP_POLL_S)
                waited += PREP_POLL_S
                text = self._prep_of(event_id)
        except Exception as exc:  # noqa: BLE001 - PawnError
            logger.warning("calls: no prep for %s: %s", event_id, exc)
            self.ctx.ui.update(wid, {"prep_state": "failed"})
            return
        self.ctx.ui.update(wid, {"prep": text, "prep_state": "ready"} if text else {"prep_state": "failed"})

    def _prep_of(self, event_id: str) -> str:
        return next((b["prep"] for b in self.events() if b["event_id"] == event_id), "")

    # ------------------------------------------------------------------ voice

    def _upcoming(self, ctx: CommandContext) -> tuple[Optional[list[dict[str, Any]]], str]:
        """(events not over yet, "") or (None, why not)."""
        if self.server is None:
            return None, ctx.t("Per il calendario mi serve pawn-server.", "I need pawn-server for the calendar.")
        try:
            rows = self.events()
        except Exception as exc:  # noqa: BLE001 - PawnError
            logger.warning("calls: planner not read: %s", exc)
            return None, ctx.t("Non riesco a leggere il calendario.", "I can't read the calendar.")
        now = self.now()
        return [b for b in rows if (parse_time(b["end"]) or parse_time(b["start"])) > now], ""

    @intent(
        "calls.today",
        "the user asks which meetings or calls are planned today",
        examples=("che riunioni ho oggi", "quali call ho oggi", "what meetings do I have today"),
        phrase=False,
    )
    def today(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        rows, why = self._upcoming(ctx)
        if rows is None:
            return why
        rows = [b for b in rows if parse_time(b["start"]).date() <= self.now().date()]
        if not rows:
            return ctx.t("Oggi non hai altre riunioni.", "You have no more meetings today.")
        listed = ", ".join(
            ctx.t(f"alle {parse_time(b['start']):%H:%M} {b['title']}", f"{b['title']} at {parse_time(b['start']):%H:%M}")
            for b in rows
        )
        if len(rows) == 1:
            return ctx.t(f"Oggi hai una riunione: {listed}.", f"You have one meeting today: {listed}.")
        return ctx.t(f"Oggi hai {len(rows)} riunioni: {listed}.", f"You have {len(rows)} meetings today: {listed}.")

    @intent(
        "calls.prep",
        "the user wants to be prepared or briefed for the next meeting or call",
        examples=(
            "preparami per la prossima call", "preparami per la prossima riunione", "brief me for the next call",
        ),
        phrase=False,
    )
    def prep(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        rows, why = self._upcoming(ctx)
        if rows is None:
            return why
        now = self.now()
        brief = next((b for b in rows if parse_time(b["start"]) >= now), rows[0] if rows else None)
        if brief is None:
            return ctx.t("Non vedo riunioni fino a domani.", "I see no meetings until tomorrow.")
        self.show(brief)
        start = parse_time(brief["start"])
        day = "" if start.date() == now.date() else ctx.t("domani ", "tomorrow ")
        who = _names(brief["attendees"], ctx)
        head = ctx.t(f"{brief['title']}, {day}alle {start:%H:%M}", f"{brief['title']}, {day}at {start:%H:%M}")
        head += ctx.t(f", con {who}. ", f", with {who}. ") if who else ". "
        if brief["prep"]:
            return head + ctx.t("La preparazione è sullo schermo.", "The prep is on screen.")
        self.prepare(self._wid(brief["event_id"]), brief["event_id"])
        return head + ctx.t("Preparo gli appunti e li metto sullo schermo.", "I'm writing the prep, it will be on screen.")
