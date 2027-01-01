"""FastAPI app: static HUD + WebSocket meter/event fan-out."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, urlencode, urlsplit

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from pawn_assistant.config import Settings
from pawn_assistant.pipeline.loop import WakeLoop
from pawn_assistant.configui.assistant import AssistantConfig
from pawn_assistant.server.hub import PROTOCOL_VERSION, Hub
from pawn_assistant.server.recorder_routes import install_recorder_routes, recorder_status, reload_recorder
from pawn_assistant.server.settings_routes import install_settings_routes
from pawn_assistant.server.origin import SAFE_METHODS, allowed_origins, origin_allowed

__all__ = ["Hub", "create_app"]

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
# The Vue HUD (ui/, `make ui`) builds here; hashed files live under assets/.
DIST_DIR = STATIC_DIR / "dist"
_RESERVED = ("api/", "ws", "plugins/", "static/", "assets/", "health")


def create_app(
    settings: Settings,
    wake_loop: Optional[WakeLoop] = None,
    *,
    overrides: Optional[dict[str, Any]] = None,
) -> FastAPI:
    hub = Hub(idle_meter_hz=settings.idle_meter_hz)
    origins = allowed_origins(settings.host, settings.port, settings.allowed_origins or ())
    state: dict[str, Any] = {"settings": settings, "loop": wake_loop, "hub": hub}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        loop = asyncio.get_running_loop()
        hub.bind_loop(loop)
        wl = state["loop"]
        if wl is None:
            wl = WakeLoop(
                settings,
                on_event=hub.publish_threadsafe,
                on_meter=hub.publish_threadsafe,
            )
            state["loop"] = wl
            if settings.turn_journal:
                from pawn_assistant.commands.base import default_state_dir
                from pawn_assistant.pipeline.journal import TurnJournal

                wl.journal = TurnJournal(default_state_dir(), state=wl.journal_state)
        try:
            wl.start()
        except Exception:
            logger.exception("wake loop failed to start")
        yield
        wl.stop()

    app = FastAPI(title="Pawn Assistant", lifespan=lifespan)
    app.state.pawn = state

    def on_live(live: Settings, paths: list[str]) -> None:
        wl = state["loop"]
        if "hud.meter_hz" in paths and wl is not None:
            wl._meter_interval = 1.0 / live.meter_hz
        if "hud.idle_meter_hz" in paths:
            hub.set_idle_meter_hz(live.idle_meter_hz)

    def on_saved(paths: list[str]) -> None:
        if any(p.startswith("recorder.") for p in paths):
            reload_recorder(state["loop"])

    config_ui = AssistantConfig(settings, overrides=overrides, on_live=on_live, on_saved=on_saved)
    state["config"] = config_ui
    install_settings_routes(app, config_ui, hub, lambda: state["loop"])
    install_recorder_routes(app, config_ui, lambda: state["loop"])

    @app.middleware("http")
    async def check_origin(request: Request, call_next):
        # State-changing HTTP routes must come from the HUD itself (see server/origin.py).
        if request.method not in SAFE_METHODS and not origin_allowed(
            request.headers.get("origin"), origins
        ):
            return JSONResponse({"detail": "origin not allowed"}, status_code=403)
        return await call_next(request)

    @app.get("/health")
    async def health() -> dict:
        wl: WakeLoop = app.state.pawn["loop"]
        return {"ok": True, **wl.snapshot_status()}

    def _index() -> FileResponse:
        page = DIST_DIR / "index.html"
        if not page.is_file():
            raise HTTPException(
                status_code=503,
                detail="HUD not built: run `make ui` (or `npm --prefix ui run build`)",
            )
        # The shell page must never be cached: it names the current hashed assets.
        return FileResponse(page, headers={"Cache-Control": "no-cache"})

    @app.get("/")
    async def index() -> FileResponse:
        return _index()

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        origin = ws.headers.get("origin")
        if not origin_allowed(origin, origins):
            logger.warning("refused HUD websocket from origin %s", origin)
            await ws.close(code=1008)  # policy violation; the handshake gets a 403
            return
        await ws.accept()
        wl: WakeLoop = app.state.pawn["loop"]
        settings = app.state.pawn["settings"]
        hello = {
            "type": "hello",
            "protocol": PROTOCOL_VERSION,
            "wake_model": settings.wake_model,
            "wake_threshold": settings.wake_threshold,
            "device_name": wl.capture.device_info.name,
            "sample_rate": settings.sample_rate,
            "status": wl.snapshot_status(),
            "gain": await asyncio.to_thread(wl.gain.state),
            "language": wl.language_state(),
            "audio_route": await asyncio.to_thread(wl.audio_route_state),
            "commands": wl.commands.describe(),
            "assets": wl.commands.assets(),
            "ui": wl.ctx.ui.snapshot(),
            "now_ms": round(time.time() * 1000),
            "recorder": recorder_status(wl),
            "prompts": settings.prompt_presets(),
        }
        await ws.send_text(json.dumps(hello))
        client = await hub.add(ws)
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("type") == "subscribe":
                    await hub.subscribe(client, msg)
                elif msg.get("type") == "set_gain":
                    try:
                        value = float(msg["value"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    state = await asyncio.to_thread(wl.gain.set, value)
                    await hub.publish({"type": "gain", **state})
                elif msg.get("type") == "set_language":
                    # The tracker publishes the new state itself (on_event → hub).
                    if not await asyncio.to_thread(wl.set_language, str(msg.get("mode") or "")):
                        await ws.send_text(json.dumps(wl.language_state()))
                elif msg.get("type") == "set_audio_route":
                    # The loop publishes the new state itself (on_event → hub).
                    rid = msg.get("id")
                    if rid is None:
                        await hub.publish(await asyncio.to_thread(wl.audio_route_state, True))
                    elif not await asyncio.to_thread(wl.set_audio_route, str(rid)):
                        await ws.send_text(json.dumps(await asyncio.to_thread(wl.audio_route_state)))
                elif msg.get("type") == "set_command":
                    name = str(msg.get("name") or "")
                    enabled = bool(msg.get("enabled"))
                    await asyncio.to_thread(wl.set_command_enabled, name, enabled)
                    await hub.publish({"type": "commands", "commands": wl.commands.describe()})
                elif msg.get("type") == "ui_action":
                    wid = str(msg.get("id") or "")
                    action = str(msg.get("action") or "")
                    data = msg.get("data") if isinstance(msg.get("data"), dict) else {}
                    if wid and action:
                        await asyncio.to_thread(wl.ui_action, wid, action, data)
                elif msg.get("type") == "set_listen":
                    # Listen mode: the next status message carries the result.
                    paused = msg.get("paused")
                    wl.set_wake_paused(None if paused is None else bool(paused))
                elif msg.get("type") == "stop_speaking":
                    wl.stop_speaking()
                elif msg.get("type") == "prompt":
                    text = str(msg.get("text") or "").strip()
                    reason = None
                    if not text:
                        reason = "empty"
                    elif getattr(wl, "router", None) is None:
                        reason = "unavailable"
                    elif not wl.submit_text(text):
                        reason = "busy"
                    if reason is not None:
                        await ws.send_text(json.dumps(
                            {"type": "event", "name": "prompt_rejected", "text": text, "reason": reason}
                        ))
        except WebSocketDisconnect:
            pass
        finally:
            await hub.disconnect(ws)

    @app.get("/plugins/{command}/{path:path}")
    async def plugin_asset(command: str, path: str) -> FileResponse:
        wl: WakeLoop = app.state.pawn["loop"]
        target = wl.commands.asset_path(command, path)
        if target is None:
            raise HTTPException(status_code=404)
        return FileResponse(target, headers={"Cache-Control": "no-cache"})

    @app.get("/tor")
    async def open_in_tor(url: str = "") -> RedirectResponse:
        """An onion link in an answer: open it in the portal's Tor browser.

        The address goes after ``#``, so it is not sent to pawn-server here.
        """
        server = str((settings.commands.get("pawn") or {}).get("server_url") or "").rstrip("/")
        host = (urlsplit(url).hostname or "") if url.startswith(("http://", "https://")) else ""
        if not host.endswith(".onion"):
            raise HTTPException(status_code=400, detail="not an onion address")
        if not server:
            raise HTTPException(status_code=503, detail="no pawn-server configured")
        target = f"{server}/portal/#/browser?{urlencode({'profile': 'tor', 'url': url}, quote_via=quote)}"
        return RedirectResponse(target, headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    app.mount(
        "/assets",
        StaticFiles(directory=str(DIST_DIR / "assets"), check_dir=False),
        name="assets",
    )

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> FileResponse:
        # Client-side routes (/settings, /recorder, …) load the HUD; unknown files 404.
        if path.startswith(_RESERVED) or "." in path.rsplit("/", 1)[-1]:
            raise HTTPException(status_code=404)
        return _index()

    return app
