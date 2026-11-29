"""``/api/recorder/*``: the HUD's way to the recorder, and the S3 check of its settings.

The recorder's settings are the ``recorder:`` section of PAWN's YAML, so the
settings UI edits them through ``/api/settings/assistant`` like any other key; a save
that touches ``recorder.*`` reloads the in-process recorder once no take is running.
With ``commands.recorder.mode: remote`` the recorder token stays here
(``commands.recorder.token``; the browser never sees it).
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Optional

from fastapi import Body, FastAPI, HTTPException

from pawn_assistant.commands.builtin.recorder import RecorderCommand
from pawn_assistant.commands.builtin.recorder.client import RecorderClient, RecorderError
from pawn_assistant.commands.builtin.recorder.local import load_section
from pawn_assistant.configui.assistant import AssistantConfig

ACTIONS = {"start", "stop", "flush", "note", "screenshot"}


def _plugin(wl: Any) -> Optional[RecorderCommand]:
    commands = getattr(wl, "commands", None)
    get = getattr(commands, "get", None)
    cmd = get("recorder") if get is not None else None
    return cmd if isinstance(cmd, RecorderCommand) else None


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

    @app.post("/api/recorder/{action}")
    async def act(action: str, body: dict = Body(default={})) -> dict:
        if action not in ACTIONS:
            raise HTTPException(status_code=404)
        c = client()
        if action == "start":
            return await call(lambda: c.start(body.get("label")))
        if action == "note":
            text = str(body.get("text") or "").strip()
            if not text:
                raise HTTPException(status_code=400, detail="text is required")
            return await call(lambda: c.note(text))
        return await call(getattr(c, action))

    # ---------------------------------------------------------------- settings helpers

    @app.post("/api/settings/assistant/test-s3")
    async def test_s3(body: dict = Body(default={})) -> dict:
        """head_bucket with the saved ``recorder.s3``, overlaid with unsaved form values."""
        changes = body.get("changes") or {}
        if not isinstance(changes, dict):
            raise HTTPException(status_code=400, detail="expected {changes: {...}}")
        return await asyncio.to_thread(check_s3, config, changes)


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
