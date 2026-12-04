"""HTTP routes for the settings UI: assistant settings, restart, devices, voices.

All state-changing routes sit behind the Origin check in app.py.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import threading
from typing import Any, Callable, Optional

from fastapi import Body, FastAPI, HTTPException

from pawn_assistant.configui.assistant import AssistantConfig, SettingsError
from pawn_assistant.server.hub import Hub

logger = logging.getLogger(__name__)
_voice_lock = threading.Lock()


def _call(fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except SettingsError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


def restart_process(stop: Callable[[], None]) -> None:
    """Replace this process with a fresh ``serve`` (same argv, same PID, same unit)."""
    try:
        stop()
    except Exception:
        logger.exception("stop before restart failed")
    logger.warning("restarting: %s", " ".join(sys.argv))
    os.execv(sys.executable, [sys.executable, *sys.argv])


def install_settings_routes(
    app: FastAPI, config: AssistantConfig, hub: Hub, loop: Callable[[], Any]
) -> None:
    async def broadcast(result: dict[str, Any]) -> None:
        await hub.publish(
            {
                "type": "settings_applied",
                "daemon": "assistant",
                "live": result.get("applied_live", []),
                "restart": result.get("apply", {}).get("restart", []),
                "restart_pending": result.get("restart_pending", []),
            }
        )

    @app.get("/api/settings/assistant")
    async def get_settings() -> dict:
        return await asyncio.to_thread(config.get)

    @app.post("/api/settings/assistant/validate")
    async def validate(body: dict = Body(...)) -> dict:
        return await asyncio.to_thread(config.validate, body.get("changes") or {}, body.get("reset") or [])

    @app.patch("/api/settings/assistant")
    async def save(body: dict = Body(...)) -> dict:
        result = await asyncio.to_thread(
            _call, lambda: config.save(body.get("changes") or {}, body.get("reset") or [])
        )
        if result.get("saved"):
            await broadcast(result)
        return result

    @app.post("/api/settings/assistant/revert")
    async def revert() -> dict:
        result = await asyncio.to_thread(_call, config.revert)
        await broadcast(result)
        return result

    @app.post("/api/system/restart")
    async def restart() -> dict:
        wl = loop()
        await hub.publish({"type": "event", "name": "restarting"})

        def later() -> None:
            restart_process(wl.stop if wl is not None else (lambda: None))

        threading.Timer(0.4, later).start()
        return {"ok": True, "restarting": True}

    @app.post("/api/system/wake")
    async def wake(body: dict = Body(...)) -> dict:
        wl = loop()
        if wl is None:
            raise HTTPException(status_code=503, detail="wake loop not running")
        # {} toggles; {"paused": true|false} forces; {"paused": null} or
        # {"auto": true} follows recordings again (listen mode).
        if body.get("auto") or ("paused" in body and body["paused"] is None):
            wl.set_wake_paused(None)
        else:
            paused = body.get("paused")
            if paused is None:
                paused = not getattr(wl, "wake_paused", False)  # toggle
            wl.set_wake_paused(bool(paused))
        return {
            "wake_paused": wl.wake_paused,
            "wake_pause_reason": getattr(wl, "wake_pause_reason", None),
            "wake_override": getattr(wl, "wake_override", None),
        }

    @app.get("/api/audio/devices")
    async def devices() -> dict:
        from pawn_assistant.audio.capture import _is_skippable, list_input_devices

        listed = await asyncio.to_thread(list_input_devices)
        wl = loop()
        active = wl.capture.device_info.name if wl is not None else None
        return {
            "active": active,
            "devices": [{**d, "skip": _is_skippable(d["name"])} for d in listed],
        }

    @app.get("/api/backends/models")
    async def backend_models() -> dict:
        """pawn-server's model catalog, to pin a model per role (intent / phrase)."""
        from pawn_assistant.backends import EdgeError, RemoteHub

        hub = RemoteHub.from_settings(config.settings)
        picked = {
            "intent": hub.cfg.intent_model,
            "phrase": hub.cfg.phrase_model,
            "conversation": hub.cfg.conversation_model,
        }
        if not hub.cfg.configured:
            return {"online": False, "error": "no pawn-server configured", "picked": picked, "models": []}
        try:
            catalog = await asyncio.to_thread(hub.client.models)
        except EdgeError as exc:
            return {"online": False, "error": str(exc), "picked": picked, "models": []}
        models = [
            {"id": str(m.get("id") or ""), "provider": str(m.get("provider") or "")}
            for m in catalog.get("models") or []
            if m.get("id")
        ]
        return {"online": True, "default": catalog.get("default"), "picked": picked, "models": models}

    @app.get("/api/voices")
    async def voices(lang: Optional[str] = None) -> dict:
        from pawn_assistant.audio.voices import load_catalog

        catalog, online = await asyncio.to_thread(load_catalog)
        want = (lang or config.settings.reply_language or "").lower()
        items = [
            {
                "id": v.id,
                "locale": v.locale,
                "name": v.name,
                "quality": v.quality,
                "speakers": v.speakers,
                "size_mb": round(v.size_mb, 1),
                "installed": v.installed,
            }
            for v in catalog
            if not want or v.lang == want
        ]
        return {"online": online, "current": config.settings.tts_voice, "voices": items}

    @app.post("/api/voices/test")
    async def voice_test(body: dict = Body(...)) -> dict:
        from pawn_assistant.audio.tts import PiperTTS
        from pawn_assistant.audio.voices import sample_text

        wl = loop()
        if wl is not None and wl.state.value != "IDLE":
            raise HTTPException(status_code=409, detail="PAWN is busy")
        voice = str(body.get("voice") or config.settings.tts_voice)
        s = config.settings

        def run() -> dict:
            if not _voice_lock.acquire(blocking=False):
                raise HTTPException(status_code=409, detail="a voice test is already playing")
            try:
                tts = PiperTTS(
                    voice=voice,
                    length_scale=float(body.get("length_scale") or s.tts_length_scale),
                    volume=float(body.get("volume") or s.tts_volume),
                    idle_unload_s=0,
                    speaker_id=body.get("speaker_id", s.tts_speaker_id),
                )
                tts.load()
                speech = tts.speak(str(body.get("text") or sample_text(s.reply_language)))
                return {"ok": True, "voice": voice, "synth_ms": round(speech.synth_ms), "duration_ms": round(speech.duration_ms)}
            except HTTPException:
                raise
            except Exception as exc:
                raise HTTPException(status_code=422, detail=f"{voice}: {exc}") from exc
            finally:
                _voice_lock.release()

        return await asyncio.to_thread(run)
