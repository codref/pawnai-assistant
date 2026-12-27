"""``/api/recorder/*``: the HUD's way to the recorder, and the S3 check of its settings.

The recorder's settings are the ``recorder:`` section of PAWN's YAML, so the
settings UI edits them through ``/api/settings/assistant`` like any other key; a save
that touches ``recorder.*`` reloads the in-process recorder once no take is running.
With ``commands.recorder.mode: remote`` the recorder token stays here
(``commands.recorder.token``; the browser never sees it).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable, Optional

from fastapi import Body, FastAPI, HTTPException

from pawn_assistant.commands.builtin.recorder import RecorderCommand
from pawn_assistant.commands.builtin.recorder.client import RecorderClient, RecorderError
from pawn_assistant.commands.builtin.recorder.local import load_section
from pawn_assistant.configui.assistant import AssistantConfig

logger = logging.getLogger(__name__)

ACTIONS = {"start", "stop", "flush", "note", "mark", "screenshot"}
COMBINED_ACTIONS = {"create", "recreate", "remove", "persist", "unpersist"}
AMBIENT_ACTIONS = {"enable", "disable", "cut", "source", "meter"}
CANDIDATE_ACTIONS = {"promote", "discard", "rename"}
MAX_PAST_SESSIONS = 30


def _plugin(wl: Any) -> Optional[RecorderCommand]:
    commands = getattr(wl, "commands", None)
    get = getattr(commands, "get", None)
    cmd = get("recorder") if get is not None else None
    return cmd if isinstance(cmd, RecorderCommand) else None


def _calls(wl: Any) -> Any:
    """The ``calls`` plugin when it is on, else None."""
    commands = getattr(wl, "commands", None)
    enabled = getattr(commands, "is_enabled", None)
    return commands.get("calls") if enabled is not None and enabled("calls") else None


def recorder_status(wl: Any) -> dict:
    cmd = _plugin(wl)
    return cmd.status if cmd is not None else {"reachable": False, "recording": False, "disabled": True}


def install_recorder_routes(app: FastAPI, config: AssistantConfig, loop: Callable[[], Any]) -> None:
    def client() -> RecorderClient:
        cmd = _plugin(loop())
        if cmd is None:
            raise HTTPException(status_code=404, detail="recorder module is off")
        return cmd.client

    async def call(fn: Callable[[], Any]) -> Any:
        try:
            return await asyncio.to_thread(fn)
        except RecorderError as exc:
            status = exc.status or 502
            detail: Any = exc.payload if exc.payload.get("errors") else exc.message
            raise HTTPException(status_code=status, detail=detail) from exc

    @app.get("/api/recorder/status")
    async def status() -> dict:
        return recorder_status(loop())

    @app.get("/api/recorder/options")
    async def options() -> dict:
        """Everything the start popover needs in one call."""
        c = client()
        return await call(lambda: start_options(c))

    @app.get("/api/recorder/event")
    async def event() -> dict:
        """The planned call to name a take after (its own request: it asks pawn-server)."""
        calls = _calls(loop())
        try:
            return {"event": await asyncio.to_thread(calls.current) if calls is not None else None}
        except Exception as exc:  # noqa: BLE001 - PawnError: the form works without it
            logger.info("no event suggestion: %s", exc)
            return {"event": None}

    @app.get("/api/recorder/combined")
    async def combined_status() -> dict:
        c = client()
        return await call(lambda: c.combined())

    @app.post("/api/recorder/combined/{action}")
    async def combined_act(action: str, body: dict = Body(default={})) -> dict:
        if action not in COMBINED_ACTIONS:
            raise HTTPException(status_code=404)
        c = client()
        extra = {k: body[k] for k in ("mic", "speaker") if isinstance(body.get(k), str) and body[k]}
        return await call(lambda: c.combined(action, extra))

    @app.get("/api/recorder/ambient")
    async def ambient_status() -> dict:
        c = client()
        return await call(lambda: c.ambient())

    @app.get("/api/recorder/ambient/sources")
    async def ambient_sources() -> dict:
        c = client()
        return await call(lambda: c.ambient("sources"))

    @app.post("/api/recorder/ambient/{action}")
    async def ambient_act(action: str, body: dict = Body(default={})) -> dict:
        if action not in AMBIENT_ACTIONS:
            raise HTTPException(status_code=404)
        c = client()
        if action == "cut":
            label = body.get("label")
            if label is not None and not isinstance(label, str):
                raise HTTPException(status_code=400, detail="label must be a string")
            return await call(lambda: c.ambient("cut", label=(label or "").strip() or None))
        if action == "meter":
            on = body.get("on")
            if not isinstance(on, bool):
                raise HTTPException(status_code=400, detail="on must be a boolean")
            return await call(lambda: c.ambient("meter_on" if on else "meter_off"))
        if action == "source":
            source = body.get("source")
            if not isinstance(source, str) or not source.strip():
                raise HTTPException(status_code=400, detail="source is required")
            return await call(lambda: c.ambient("source", source=source.strip()))
        return await call(lambda: c.ambient(action))

    @app.post("/api/recorder/ambient/candidates/{cid}/{action}")
    async def candidate_act(cid: str, action: str, body: dict = Body(default={})) -> dict:
        if action not in CANDIDATE_ACTIONS:
            raise HTTPException(status_code=404)
        label = body.get("label")
        if label is not None and not isinstance(label, str):
            raise HTTPException(status_code=400, detail="label must be a string")
        c = client()
        return await call(lambda: c.ambient(action, cid, (label or "").strip() or None))

    @app.post("/api/recorder/{action}")
    async def act(action: str, body: dict = Body(default={})) -> dict:
        if action not in ACTIONS:
            raise HTTPException(status_code=404)
        c = client()
        if action == "start":
            label, sink, device_id = _start_args(body)
            event_id = body.get("event_id")
            calls = _calls(loop()) if isinstance(event_id, str) and event_id else None
            if calls is not None:
                return await call(lambda: calls.record(event_id, label, sink=sink, device_id=device_id))
            return await call(lambda: c.start(label, sink, device_id))
        if action == "note":
            text = str(body.get("text") or "").strip()
            if not text:
                raise HTTPException(status_code=400, detail="text is required")
            return await call(lambda: c.note(text))
        if action == "mark":
            plugin = _plugin(loop())
            mark = plugin.mark_text() if plugin is not None else "★"
            return await call(lambda: c.note(mark))
        return await call(getattr(c, action))

    # ---------------------------------------------------------------- settings helpers

    @app.post("/api/settings/assistant/test-s3")
    async def test_s3(body: dict = Body(default={})) -> dict:
        """head_bucket with the saved ``recorder.s3``, overlaid with unsaved form values."""
        changes = body.get("changes") or {}
        if not isinstance(changes, dict):
            raise HTTPException(status_code=400, detail="expected {changes: {...}}")
        return await asyncio.to_thread(check_s3, config, changes)


def _start_args(body: dict) -> tuple[Optional[str], Optional[str], Optional[int]]:
    label = body.get("label")
    if label is not None and not isinstance(label, str):
        raise HTTPException(status_code=400, detail="label must be a string")
    sink = body.get("sink")
    if sink is not None and not isinstance(sink, str):
        raise HTTPException(status_code=400, detail="sink must be a string")
    device_id = body.get("device_id")
    if device_id is not None and (isinstance(device_id, bool) or not isinstance(device_id, int)):
        raise HTTPException(status_code=400, detail="device_id must be an integer")
    return (label or "").strip() or None, sink or None, device_id


def past_sessions(sessions: list) -> list[dict]:
    """Names to attach a take to: one row per label, newest first."""
    seen: dict[str, dict] = {}
    for s in sessions:
        label = str(s.get("session_label") or s.get("session_id") or "").strip()
        if not label or label in seen:
            continue
        seen[label] = {
            "label": label,
            "started_at": s.get("started_at"),
            "takes": len(s.get("take_ids") or []) or 1,
            "named": bool(s.get("named")) or label != s.get("session_id"),
        }
        if len(seen) >= MAX_PAST_SESSIONS:
            break
    return list(seen.values())


def start_options(c: Any) -> dict:
    """Past session names, inputs, sinks, combined_io and the configured default source."""

    def safe(fn: Callable[[], dict], key: str) -> list:
        try:
            return list(fn().get(key) or [])
        except RecorderError:
            return []

    try:
        capture = c.capture()
    except RecorderError as exc:
        capture = {"defaults": {}, "combined": {"available": False, "active": False, "error": exc.message}}
    recording = bool(c.status().get("recording"))
    # PortAudio enumeration opens the audio layer: skip it while a take holds it.
    devices = [] if recording else [
        {"id": d.get("id"), "name": d.get("name"), "is_default": bool(d.get("is_default"))}
        for d in safe(c.devices, "devices")
    ]
    return {
        "recording": recording,
        "sessions": past_sessions(safe(c.sessions, "sessions")),
        "devices": devices,
        "sinks": safe(c.sinks, "sinks"),
        "combined": capture.get("combined") or {},
        "defaults": capture.get("defaults") or {},
    }


def reload_recorder(wl: Any) -> None:
    """After a save touching ``recorder.*``: rebuild the in-process recorder when idle."""
    cmd = _plugin(wl)
    if cmd is not None and cmd.host is not None:
        cmd.host.request_reload()


def check_s3(config: AssistantConfig, changes: dict) -> dict:
    from pawnai_recorder.core.s3_upload import S3Uploader

    saved = load_section(config.path).get("s3") or {}
    merged = dict(saved) if isinstance(saved, dict) else {}
    for path, value in changes.items():
        if path.startswith("recorder.s3.") and value not in (None, ""):
            merged[path[len("recorder.s3."):]] = value
    try:
        ok = bool(S3Uploader.from_dict(dict(merged)).check_bucket())
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "bucket": merged.get("bucket"), "error": str(exc)}
    return {"ok": ok, "bucket": merged.get("bucket"), "error": None if ok else "bucket not reachable"}
