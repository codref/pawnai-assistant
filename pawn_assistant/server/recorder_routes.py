"""``/api/recorder/*`` and ``/api/settings/recorder/*``: the HUD's way to the recorder.

Embedded (default) these call the in-process recorder directly. With
``commands.recorder.mode: remote`` the recorder token stays here
(``commands.recorder.token``; the browser never sees it), and saving the recorder's
``api.token`` also updates ours so the link survives the recorder's restart.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Optional

from fastapi import Body, FastAPI, HTTPException

from pawn_assistant.commands.builtin.recorder import RecorderCommand
from pawn_assistant.commands.builtin.recorder.client import RecorderClient, RecorderError
from pawn_assistant.configui.assistant import AssistantConfig, SettingsError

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

    # ---------------------------------------------------------------- settings proxy

    @app.get("/api/settings/recorder")
    async def get_settings() -> dict:
        return await call(lambda: client().call("GET", "/config"))

    @app.post("/api/settings/recorder/validate")
    async def validate(body: dict = Body(...)) -> dict:
        return await call(lambda: client().call("POST", "/config/validate", body))

    @app.post("/api/settings/recorder/test-s3")
    async def test_s3(body: dict = Body(default={})) -> dict:
        return await call(lambda: client().call("POST", "/config/test-s3", body, timeout=20))

    @app.patch("/api/settings/recorder")
    async def save(body: dict = Body(...)) -> dict:
        result = await call(lambda: client().call("PATCH", "/config", body))
        token = (body.get("changes") or {}).get("api.token")
        cmd = _plugin(loop())
        remote = cmd is not None and not cmd.embedded
        if result.get("saved") and token is not None and remote:
            # Keep the link: the recorder restarts with the new token.
            try:
                await asyncio.to_thread(config.save, {"commands.recorder.token": token})
            except SettingsError:
                pass
            cmd.client.token = str(token)
        return result

    @app.post("/api/settings/recorder/revert")
    async def revert() -> dict:
        return await call(lambda: client().call("POST", "/config/revert", {}))
