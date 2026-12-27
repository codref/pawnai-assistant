"""Control-plane operations the HTTP handlers call."""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from .catalog import load_catalog, overlay_live, session_by_id
from .settings import ConfigError, RecorderSettings

_SESSION_ID = re.compile(r"^[A-Za-z0-9._-]+$")
_SOURCE = re.compile(r"^[A-Za-z0-9._:@+-]{1,200}$")  # pulse source names and @DEFAULT_*@ aliases
_MISSING = object()


class ApiError(Exception):
    """HTTP error with a JSON ``error`` message."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class RecorderService:
    """One long-lived :class:`RecordingSession` plus the JSONL catalog."""

    def __init__(
        self,
        session: Any,
        log_path: Path,
        list_devices: Optional[Callable[[], list]] = None,
        list_sinks: Optional[Callable[[], list]] = None,
        settings: Optional[RecorderSettings] = None,
        capture: Optional[dict] = None,
    ) -> None:
        self.session = session
        self.settings = settings
        # A start that names no source records the configured default, not the last one used.
        self.default_sink: Optional[str] = getattr(session, "sink", None)
        self.default_device_id: Optional[int] = getattr(session, "device_id", None)
        combined = (capture or {}).get("combined")
        self.combined_cfg: dict = combined if isinstance(combined, dict) else {}
        self.log_path = Path(log_path)
        self.list_devices = list_devices or _default_devices
        self.list_sinks = list_sinks or _default_sinks
        self._lock = threading.Lock()
        # combined_io disappears when PulseAudio restarts: put it back before a
        # running take reconnects to it.
        session.before_reconnect = self._ensure_combined

    def handle(self, method: str, path: str, body: Optional[dict]) -> tuple:
        """Dispatch one request. Returns ``(status, payload)``."""
        route = path.split("?", 1)[0]
        if len(route) > 1 and route.endswith("/"):
            route = route[:-1]
        payload = body or {}

        if method == "GET" and route == "/health":
            return 200, {"ok": True}
        if method == "GET" and route == "/status":
            return 200, self.session.snapshot()
        if method == "GET" and route == "/devices":
            return 200, {"devices": self._call_list(self.list_devices)}
        if method == "GET" and route == "/sinks":
            return 200, {"sinks": self._call_list(self.list_sinks)}
        if method == "GET" and route == "/sessions":
            return 200, {"sessions": self.sessions()}
        if method == "POST" and route == "/sessions/start":
            return 200, self.start(payload)
        if method == "POST" and route == "/sessions/stop":
            return 200, self.stop()
        if method == "POST" and route == "/sessions/flush":
            return 200, self.flush()
        if method == "POST" and route == "/sessions/notes":
            return 200, self.add_note(payload)
        if method == "POST" and route == "/sessions/screenshot":
            return 200, self.screenshot()
        if method == "GET" and route == "/capture":
            return 200, {
                "defaults": {"sink": self.default_sink, "device_id": self.default_device_id},
                "combined": self.combined_status(),
            }
        if method == "GET" and route == "/capture/combined":
            return 200, self.combined_status()
        if method == "POST" and route.startswith("/capture/combined/"):
            return 200, self.combined(route[len("/capture/combined/"):], payload)
        if route == "/ambient" or route.startswith("/ambient/"):
            return 200, self._ambient(method, route, payload)
        if route == "/config" or route.startswith("/config/"):
            return self._config(method, route, payload)
        if method == "GET" and route.startswith("/sessions/"):
            session_id = route[len("/sessions/"):]
            found = self.session_detail(session_id)
            if found is None:
                raise ApiError(404, "session not found")
            return 200, found
        raise ApiError(404, "not found")

    def _config(self, method: str, route: str, body: dict) -> tuple:
        if self.settings is None:
            raise ApiError(404, "config editing is not enabled")
        changes = body.get("changes") or {}
        reset = body.get("reset") or []
        if not isinstance(changes, dict) or not isinstance(reset, list):
            raise ApiError(400, "expected {changes: {...}, reset: [...]}")
        try:
            if method == "GET" and route == "/config":
                return 200, self.settings.get()
            if method == "POST" and route == "/config/validate":
                return 200, self.settings.validate(changes, reset)
            if method == "PATCH" and route == "/config":
                return 200, self.settings.save(changes, reset)
            if method == "POST" and route == "/config/revert":
                return 200, self.settings.revert()
            if method == "POST" and route == "/config/test-s3":
                return 200, self._test_s3(changes)
        except ConfigError as exc:
            if exc.detail:
                return exc.status, {"error": exc.message, **exc.detail}
            raise ApiError(exc.status, exc.message) from exc
        raise ApiError(404, "not found")

    def _test_s3(self, changes: dict) -> dict:
        """head_bucket with the saved s3 settings, overlaid with unsaved form values."""
        from pawnai_recorder.core.s3_upload import S3Uploader

        from . import configyaml

        saved = configyaml.load(self.settings.path).get("s3") or {}
        merged = {k: saved[k] for k in saved}
        for path, value in changes.items():
            if path.startswith("s3.") and value not in (None, ""):
                merged[path[3:]] = value
        try:
            uploader = S3Uploader.from_dict(dict(merged))
            ok = bool(uploader.check_bucket())
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": ok, "bucket": merged.get("bucket"), "error": None if ok else "bucket not reachable"}

    def sessions(self) -> list:
        """History from the log, with the open take overlaid."""
        catalog = load_catalog(self.log_path)
        return overlay_live(catalog, self.session.snapshot())

    def session_detail(self, session_id: str) -> Optional[dict]:
        if not session_id or not _SESSION_ID.match(session_id):
            return None
        return session_by_id(self.sessions(), session_id)

    def start(self, body: dict) -> dict:
        """Begin a take. 409 when one is already running."""
        with self._lock:
            if self.session.is_recording:
                raise ApiError(409, "already recording")
            previous = self.session.session_value() if self.session.elapsed_sec() else None
            self._apply_start_options(body)
            # A new recording restarts the clock; reusing the last take's label
            # continues that session, so its total keeps counting.
            label = self.session.session_label
            new_session = label is None or label != previous
            self._ensure_combined()
            try:
                self.session.start(new_session=new_session)
            except Exception as exc:
                raise ApiError(500, str(exc)) from exc
        return self.session.snapshot()

    def stop(self) -> dict:
        with self._lock:
            if not self.session.is_recording:
                raise ApiError(409, "not recording")
            try:
                self.session.stop()
            except Exception as exc:
                raise ApiError(500, str(exc)) from exc
        return self.session.snapshot()

    def flush(self) -> dict:
        if not self.session.is_recording:
            raise ApiError(409, "not recording")
        try:
            ok = bool(self.session.force_flush())
        except Exception as exc:
            raise ApiError(500, str(exc)) from exc
        if not ok:
            raise ApiError(409, "nothing to flush")
        return self.session.snapshot()

    def add_note(self, body: dict) -> dict:
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ApiError(400, "text is required")
        try:
            note = self.session.add_note(text)
        except RuntimeError as exc:
            raise ApiError(409, str(exc)) from exc
        if note is None:
            raise ApiError(400, "text is required")
        return {"note": note.to_payload()}

    def screenshot(self) -> dict:
        try:
            shot = self.session.take_screenshot()
        except RuntimeError as exc:
            raise ApiError(409, str(exc)) from exc
        return {"screenshot": shot.to_payload()}

    # ------------------------------------------------------------ ambient

    def _ambient(self, method: str, route: str, body: dict) -> dict:
        """``GET /ambient``, ``POST /ambient/{enable|disable}``, ``POST /ambient/cut``
        (body ``{label}``), ``POST /ambient/meter`` (body ``{on}``), ``GET /ambient/sources``, ``POST /ambient/source`` (body
        ``{source}``), ``POST /ambient/candidates/{id}/{promote|discard|rename}`` (body ``{label}``)."""
        monitor = getattr(self.session, "ambient", None)
        if monitor is None:
            raise ApiError(404, "ambient recording is not configured")
        if method == "GET" and route == "/ambient":
            return monitor.summary()
        if method == "POST" and route in ("/ambient/enable", "/ambient/disable"):
            if route == "/ambient/enable":
                self._ensure_combined_for(monitor.source)
                monitor.start()
            else:
                monitor.stop()
            return monitor.summary()
        if method == "POST" and route == "/ambient/meter":
            on = body.get("on")
            if not isinstance(on, bool):
                raise ApiError(400, "on must be a boolean")
            monitor.set_meter(on)
            return monitor.summary()
        if method == "POST" and route == "/ambient/cut":
            label = body.get("label")
            if label is not None and not isinstance(label, str):
                raise ApiError(400, "label must be a string")
            cand = monitor.cut((label or "").strip() or None)
            return {"candidate": cand.public() if cand is not None else None, "ambient": monitor.summary()}
        if method == "GET" and route == "/ambient/sources":
            from pawnai_recorder.core import pulse_combined

            try:
                sources = pulse_combined.list_sources()
            except pulse_combined.PulseError as exc:
                raise ApiError(503 if exc.missing else 500, exc.message) from exc
            return {"sources": sources, "current": monitor.source}
        if method == "POST" and route == "/ambient/source":
            source = body.get("source")
            if not isinstance(source, str) or not _SOURCE.match(source):
                raise ApiError(400, "source must be a PulseAudio source name")
            if monitor.enabled:
                self._ensure_combined_for(source)
            monitor.set_source(source)
            return monitor.summary()
        parts = route.split("/")
        # ["", "ambient", "candidates", id, action]
        if method == "POST" and len(parts) == 5 and parts[2] == "candidates":
            cid, action = parts[3], parts[4]
            if not _SESSION_ID.match(cid):
                raise ApiError(404, "candidate not found")
            label = body.get("label")
            if label is not None and not isinstance(label, str):
                raise ApiError(400, "label must be a string")
            try:
                if action == "promote":
                    cand = monitor.promote(cid, label)
                elif action == "discard":
                    cand = monitor.discard(cid)
                elif action == "rename":
                    cand = monitor.rename(cid, label or "")
                else:
                    raise ApiError(404, "not found")
            except KeyError as exc:
                raise ApiError(404, "candidate not found") from exc
            except ValueError as exc:
                raise ApiError(409, str(exc)) from exc
            return {"candidate": cand.public()}
        raise ApiError(404, "not found")

    def _ensure_combined_for(self, source: str) -> None:
        from pawnai_recorder.core import pulse_combined

        if not self.combined_cfg.get("ensure_on_start") or not pulse_combined.is_combined(source):
            return
        try:
            pulse_combined.create(
                self.combined_cfg.get("mic") or None, self.combined_cfg.get("speaker") or None
            )
        except pulse_combined.PulseError as exc:
            raise ApiError(503 if exc.missing else 500, f"combined sink: {exc.message}") from exc

    # ------------------------------------------------------------ combined_io sink

    def combined_status(self) -> dict:
        from pawnai_recorder.core import pulse_combined

        out = pulse_combined.status()
        out["ensure_on_start"] = bool(self.combined_cfg.get("ensure_on_start"))
        return out

    def combined(self, action: str, body: dict) -> dict:
        """create | recreate | remove | persist | unpersist. Live changes wait for no take."""
        from pawnai_recorder.core import pulse_combined

        fn = pulse_combined.ACTIONS.get(action)
        if fn is None:
            raise ApiError(404, "not found")
        with self._lock:
            if action in pulse_combined.LIVE_ACTIONS and self.session.is_recording:
                raise ApiError(409, "stop the recording before changing the sink")
            kwargs = {}
            if action in ("create", "recreate", "persist"):
                kwargs = {
                    "mic": _opt_str(body, "mic") or self.combined_cfg.get("mic") or None,
                    "speaker": _opt_str(body, "speaker") or self.combined_cfg.get("speaker") or None,
                }
            try:
                out = fn(**kwargs)
            except pulse_combined.PulseError as exc:
                raise ApiError(503 if exc.missing else 500, exc.message) from exc
        out["ensure_on_start"] = bool(self.combined_cfg.get("ensure_on_start"))
        return out

    def _ensure_combined(self) -> None:
        from pawnai_recorder.core import pulse_combined

        if not self.combined_cfg.get("ensure_on_start") or not pulse_combined.is_combined(self.session.sink):
            return
        try:
            pulse_combined.create(
                self.combined_cfg.get("mic") or None, self.combined_cfg.get("speaker") or None
            )
        except pulse_combined.PulseError as exc:
            raise ApiError(503 if exc.missing else 500, f"combined sink: {exc.message}") from exc

    def _apply_start_options(self, body: dict) -> None:
        """Each start describes its own take: a missing key means the default.

        ``session_label`` missing or null = the auto-generated name; ``sink`` /
        ``device_id`` missing = ``capture.*`` from the settings. Reusing a past
        label adds this take to that session.
        """
        label = body.get("session_label", _MISSING) if "session_label" in body else _MISSING
        device_id = body.get("device_id", _MISSING) if "device_id" in body else _MISSING
        sink = body.get("sink", _MISSING) if "sink" in body else _MISSING
        if label is not _MISSING and label is not None and not isinstance(label, str):
            raise ApiError(400, "session_label must be a string")
        if device_id is not _MISSING and device_id is not None and (
            isinstance(device_id, bool) or not isinstance(device_id, int)
        ):
            raise ApiError(400, "device_id must be an integer")
        if sink is not _MISSING and sink is not None and not isinstance(sink, str):
            raise ApiError(400, "sink must be a string")
        self.session.session_label = None if label is _MISSING else ((label or "").strip() or None)
        if device_id is _MISSING and sink is _MISSING:
            self.session.device_id = self.default_device_id
            self.session.sink = self.default_sink
        else:
            # Picking one source clears the other: a sink wins over a device in the session.
            self.session.device_id = None if device_id is _MISSING else device_id
            self.session.sink = None if sink is _MISSING else (sink or None)

    @staticmethod
    def _call_list(fn: Callable[[], list]) -> list:
        try:
            return list(fn())
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(500, str(exc)) from exc


def _opt_str(body: dict, key: str) -> Optional[str]:
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ApiError(400, f"{key} must be a string")
    return value.strip() or None


def _default_devices() -> list:
    from pawnai_recorder.core.recording import RecordingEngine, quiet_stderr

    with quiet_stderr():
        return RecordingEngine.list_devices()


def _default_sinks() -> list:
    from pawnai_recorder.core.recording import RecordingEngine

    return RecordingEngine.list_output_devices()
