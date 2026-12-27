"""Follow the recorder's ``/events`` stream and turn snapshots into HUD messages.

The recorder only pushes whole snapshots (on every change) and its input level.
Here they become a compact ``status`` plus typed events by diffing consecutive
snapshots: session started/stopped, chunk closed/uploaded/failed, job queued,
note, screenshot, error. One place decides what the HUD shows.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Optional

from .client import RecorderClient, RecorderError

logger = logging.getLogger(__name__)

Publish = Callable[[dict[str, Any]], None]
UPLOADED = ("uploaded", "diarize_published", "saved")


def take_chunks(snap: dict[str, Any]) -> list[dict[str, Any]]:
    first = int(snap.get("take_first_chunk") or 1)
    return [c for c in snap.get("chunks") or [] if int(c.get("index", 0)) >= first]


def status_of(snap: Optional[dict[str, Any]], reachable: bool) -> dict[str, Any]:
    """The HUD's view of the recorder (``{"type": "recorder", "op": "status"}``)."""
    if not reachable or snap is None:
        return {"reachable": reachable, "recording": False}
    chunks = take_chunks(snap)
    return {
        "reachable": True,
        "recording": bool(snap.get("recording")),
        "session_id": snap.get("session_id") or "",
        "session_label": snap.get("session_label") or "",
        "device_name": snap.get("device_name") or "",
        "elapsed_sec": round(float(snap.get("elapsed_sec") or 0.0), 1),
        "chunk_size_sec": int(snap.get("chunk_size_sec") or 120),
        "chunk_elapsed_sec": round(float(snap.get("chunk_elapsed_sec") or 0.0), 1),
        "chunks": [{"index": int(c.get("index", 0)), "status": c.get("status") or ""} for c in chunks],
        "pending_uploads": int(snap.get("pending_uploads") or 0),
        "notes": len(snap.get("notes") or []),
        "state": snap.get("state") or ("recording" if snap.get("recording") else "idle"),
        "source": _source(snap.get("source")),
        "delivery": _delivery(snap.get("delivery")),
        "screenshots_enabled": bool(snap.get("screenshots_enabled")),
        "last_error": snap.get("last_error"),
        "ambient": ambient_of(snap),
        "received_at_ms": round(time.time() * 1000),
    }


def _source(raw: Any) -> dict[str, Any]:
    """Is audio arriving? (An older recorder does not say: assume it is.)"""
    raw = raw if isinstance(raw, dict) else {}
    gaps = raw.get("gaps") or []
    return {
        "ok": bool(raw.get("ok", True)),
        "lost_sec": round(float(raw.get("lost_sec") or 0.0), 1),
        "silent_sec": round(float(raw.get("silent_sec") or 0.0), 1),
        "gaps_sec": round(sum(float(g.get("duration_sec") or 0.0) for g in gaps), 1),
    }


def _delivery(raw: Any) -> Optional[dict[str, Any]]:
    """Chunks of finished and running takes still on their way (None = all sent)."""
    if not isinstance(raw, dict) or not raw.get("takes"):
        return None
    total, waiting = int(raw.get("chunks_total") or 0), int(raw.get("chunks_waiting") or 0)
    return {"done": max(0, total - waiting), "total": total, "error": raw.get("error")}


def ambient_of(snap: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Compact ambient state for the HUD (None when ambient is not configured)."""
    amb = (snap or {}).get("ambient")
    if not isinstance(amb, dict):
        return None
    cur = amb.get("current") or None
    kept = [c for c in amb.get("candidates") or [] if c.get("state") in ("rejected", "undecided", "failed")]
    return {
        "enabled": bool(amb.get("enabled")),
        "source": amb.get("source") or "",
        "meter": bool(amb.get("meter")),
        "paused": amb.get("paused"),
        "error": amb.get("error"),
        "checker": bool(amb.get("checker")),
        "current": _cand(cur) if cur else None,
        "kept": [_cand(c) for c in kept[:10]],
    }


def _cand(c: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": c.get("id") or "",
        "state": c.get("state") or "",
        "label": c.get("label") or "",
        "title": c.get("title") or "",
        "reason": c.get("reason") or "",
        "started_at": c.get("started_at"),
        "closed": bool(c.get("closed")),
        "closed_at": c.get("closed_at"),
        "close_reason": c.get("close_reason") or "",
        "speech_s": round(float(c.get("speech_s") or 0.0)),
        "duration_s": round(float(c.get("duration_s") or 0.0)),
        "error": c.get("error"),
    }


def ambient_events(prev: Optional[dict[str, Any]], cur: dict[str, Any]) -> list[dict[str, Any]]:
    """Candidate state changes between two snapshots: ``ambient_<state>`` events."""
    before = {c.get("id"): c.get("state") for c in ((prev or {}).get("ambient") or {}).get("candidates") or []}
    amb = cur.get("ambient") or {}
    out: list[dict[str, Any]] = []
    for c in reversed(amb.get("candidates") or []):  # oldest first
        cid, state = c.get("id"), c.get("state")
        if before.get(cid) == state:
            continue
        if cid not in before and state == "listening":
            out.append({"name": "ambient_opened", **_cand(c)})
        elif state in ("promoted", "rejected", "undecided", "published", "failed", "discarded"):
            out.append({"name": f"ambient_{state}", **_cand(c)})
    return out


def level_of(payload: dict[str, Any]) -> dict[str, Any]:
    """The recorder's level (``db`` on its 0..120 scale = dBFS + 120) as HUD dBFS + peaks."""
    try:
        db = float(payload.get("db") or 0.0)
    except (TypeError, ValueError):
        db = 0.0
    peaks = [min(1.0, max(0.0, float(p))) for p in payload.get("peaks") or [] if isinstance(p, (int, float))]
    return {"db": round(max(-120.0, min(0.0, db - 120.0)), 1), "peaks": peaks}


def diff_events(prev: Optional[dict[str, Any]], cur: dict[str, Any]) -> list[dict[str, Any]]:
    """Typed events between two snapshots (``prev`` None = first snapshot: nothing)."""
    if prev is None:
        return []
    out: list[dict[str, Any]] = []
    was, now = bool(prev.get("recording")), bool(cur.get("recording"))
    if now and not was:
        out.append({"name": "session_started", "session_id": cur.get("session_id"), "device_name": cur.get("device_name") or ""})
    before = {int(c.get("index", 0)): c for c in prev.get("chunks") or []}
    for c in take_chunks(cur):
        idx = int(c.get("index", 0))
        old = before.get(idx, {}).get("status")
        new = c.get("status")
        if old == new:
            continue
        info = {"index": idx, "duration_sec": c.get("duration_sec"), "file_path": c.get("file_path")}
        if new == "saving":
            out.append({"name": "chunk_closed", **info})
        elif new in UPLOADED and old != "uploaded":
            out.append({"name": "chunk_uploaded" if new != "saved" else "chunk_saved", **info})
            if new == "diarize_published":
                out.append({"name": "job_queued", "index": idx, "job": "transcribe-diarize"})
        elif new == "upload_failed":
            out.append({"name": "upload_failed", **info, "error": c.get("error")})
    seen = {n.get("id") for n in prev.get("notes") or []}
    for n in cur.get("notes") or []:
        if n.get("id") not in seen:
            out.append({"name": "note_added", "text": n.get("text") or ""})
    seen = {s.get("id") for s in prev.get("screenshots") or []}
    for s in cur.get("screenshots") or []:
        if s.get("id") not in seen:
            out.append({"name": "screenshot_taken", "output": s.get("output") or ""})
    out.extend(ambient_events(prev, cur))
    ok_before, ok_now = _source(prev.get("source"))["ok"], _source(cur.get("source"))["ok"]
    if now and ok_before and not ok_now:
        out.append({"name": "source_lost", "error": cur.get("last_error")})
    elif was and ok_now and not ok_before:
        gaps = (cur.get("source") or {}).get("gaps") or [{}]
        out.append({"name": "source_restored", "gap_sec": gaps[-1].get("duration_sec")})
    err = cur.get("last_error")
    if err and err != prev.get("last_error") and ok_now:  # a lost source has its own event
        out.append({"name": "error", "message": str(err)})
    if was and not now:
        out.append({
            "name": "session_stopped",
            "session_id": prev.get("session_id"),
            "elapsed_sec": round(float(cur.get("elapsed_sec") or prev.get("elapsed_sec") or 0.0), 1),
            "chunks": len(take_chunks(cur)),
        })
    return out


class RecorderRelay:
    def __init__(self, client: RecorderClient, publish: Publish, on_change: Optional[Callable[[dict, list], None]] = None) -> None:
        self.client = client
        self.publish = publish
        self.on_change = on_change or (lambda _s, _e: None)
        self.snapshot: Optional[dict[str, Any]] = None
        self.reachable = False
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def status(self) -> dict[str, Any]:
        return status_of(self.snapshot, self.reachable)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="recorder-relay", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        delay = 1.0
        while not self._stop.is_set():
            try:
                for name, payload in self.client.events(timeout=30.0):
                    if self._stop.is_set():
                        return
                    delay = 1.0
                    self.handle(name, payload)
            except RecorderError as exc:
                logger.debug("recorder events: %s", exc.message)
            except Exception:
                logger.exception("recorder relay failed")
            if self.reachable:
                self.reachable = False
                self._emit_status()
                try:
                    self.on_change(self.status, [])  # e.g. listen mode: no take any more
                except Exception:
                    logger.exception("recorder on_change failed")
            self._stop.wait(delay)
            delay = min(10.0, delay * 2)

    def handle(self, name: str, payload: dict[str, Any]) -> None:
        if name == "snapshot":
            events = diff_events(self.snapshot, payload) if self.reachable else []
            self.snapshot = payload
            self.reachable = True
            for ev in events:
                self.publish({"type": "recorder", "op": "event", **ev})
            self._emit_status()
            self.on_change(self.status, events)
        elif name == "level":
            self.publish({"type": "recorder", "op": "level", **level_of(payload)})
        elif name == "ambient_level":
            self.publish({"type": "recorder", "op": "ambient_level", **level_of(payload)})

    def _emit_status(self) -> None:
        self.publish({"type": "recorder", "op": "status", **self.status})
