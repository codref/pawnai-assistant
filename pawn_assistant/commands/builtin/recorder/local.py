"""The recorder hosted inside ``pawn-assistant serve`` (``commands.recorder.mode: embedded``).

:class:`RecorderHost` owns one :class:`~pawnai_recorder.core.session.RecordingSession`
and its control plane (:class:`~pawnai_recorder.server.service.RecorderService`), plus:

* a ``pawn-recorder-audio`` thread that opens and closes PortAudio (the session's
  audio owner, the job the main thread does in ``pawnai-recorder serve``);
* the loopback HTTP API on ``recorder.api.bind`` (default 127.0.0.1:8765) so
  the Obsidian plugin and other local clients keep working unchanged.

Its settings are the ``recorder:`` section of PAWN's own YAML (same shape as the old
``.pawnai-recorder.yml``), edited from the PAWN settings UI like everything else.
After a save touching ``recorder.*`` the host reloads itself (new session, new
listener) as soon as no take is running, without restarting PAWN.

:class:`LocalRecorderClient` has the same surface as the HTTP
:class:`~.client.RecorderClient`, so the relay, the voice intents and the HUD routes
do not care which one they get.
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Any, Iterator, Optional

from .client import RecorderError, ambient_request, start_body

logger = logging.getLogger(__name__)

DEFAULT_BIND = "127.0.0.1:8765"
SECTION = "recorder"  # top-level key in PAWN's YAML


def load_section(settings_path: Optional[Path]) -> dict[str, Any]:
    """The ``recorder:`` mapping of PAWN's YAML (empty when the file or key is missing)."""
    if settings_path is None:
        return {}
    path = Path(os.path.expanduser(str(settings_path)))
    if not path.is_file():
        return {}
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    section = data.get(SECTION) if isinstance(data, dict) else None
    return dict(section) if isinstance(section, dict) else {}


def api_settings(section: dict[str, Any]) -> tuple[str, str]:
    """``(bind, token)`` of the loopback API from a ``recorder:`` mapping."""
    api = section.get("api") if isinstance(section.get("api"), dict) else {}
    bind = api.get("bind", DEFAULT_BIND)
    return ("" if bind in (None, False) else str(bind)), str(api.get("token") or "")


_loguru_bridged = False


def bridge_loguru(level: str = "WARNING") -> None:
    """Send the recorder's loguru output into stdlib logging (once per process)."""
    global _loguru_bridged
    if _loguru_bridged:
        return
    from loguru import logger as loguru_logger

    std = logging.getLogger("pawnai_recorder")

    def sink(message: Any) -> None:
        record = message.record
        lvl = logging.getLevelName(record["level"].name)
        if not isinstance(lvl, int):
            lvl = logging.INFO
        std.log(lvl, "%s", record["message"])
        if record["exception"] is not None:
            std.debug("recorder exception", exc_info=record["exception"])

    loguru_logger.remove()
    loguru_logger.add(sink, level=level, format="{message}")
    _loguru_bridged = True


class RecorderHost:
    """Build, run and reload the in-process recorder."""

    def __init__(self, settings_path: Optional[Path]) -> None:
        # PAWN's YAML; the ``recorder:`` section is re-read on every (re)build.
        self.settings_path = Path(os.path.expanduser(str(settings_path))) if settings_path else None
        self.bind = ""
        self.session: Any = None
        self.service: Any = None
        self._reload = threading.Event()
        self._httpd: Any = None
        self._stop = threading.Event()  # whole host
        self._gen_stop = threading.Event()  # current generation (reload ends its event streams)
        self._audio_thread: Optional[threading.Thread] = None
        self._lock = threading.RLock()
        self.error: Optional[str] = None
        # Ambient recording hooks, re-applied on every (re)build: the coherence
        # checker (edge ASR + LLM) and "is PAWN in a voice turn" probe.
        self.ambient_checker: Any = None
        self.ambient_busy: Any = None
        # ``fn(int16 samples, rate)`` for every take's audio (live insights).
        self.audio_taps: list[Any] = []

    # ------------------------------------------------------------------ lifecycle

    def start(self) -> None:
        bridge_loguru()
        self._stop.clear()
        self._audio_thread = threading.Thread(target=self._audio_loop, name="pawn-recorder-audio", daemon=True)
        self._audio_thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._audio_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=150)

    @property
    def ready(self) -> bool:
        return self.service is not None

    def request_reload(self) -> None:
        """Rebuild from the YAML once no take is running (after a settings save)."""
        self._reload.set()

    @property
    def reload_pending(self) -> bool:
        return self._reload.is_set()

    def _build(self) -> None:
        """New session + service + listener from the YAML. Runs on the audio thread."""
        from pawnai_recorder.core.config import AppConfig
        from pawnai_recorder.server.runtime import build_ambient, build_session, capture_config
        from pawnai_recorder.server.service import RecorderService

        self._reload.clear()
        section = load_section(self.settings_path)
        base = self.settings_path.parent if self.settings_path is not None else None
        cfg = AppConfig.from_mapping(section, base_dir=base)
        if not section:
            logger.warning("recorder: no `%s:` section in %s, using defaults", SECTION, self.settings_path)
        session = build_session(cfg)
        session.bind_audio_thread()
        session.request_quit = None
        session.close_drain_s = 3.0  # the outbox resumes after a reload or restart
        # Config editing goes through PAWN's settings UI, not the loopback /config routes.
        service = RecorderService(
            session, cfg.get_log_path(cfg.get_output_dir()), capture=capture_config(cfg)
        )
        ambient = build_ambient(cfg, session, base_dir=base)
        ambient.checker = self.ambient_checker
        ambient.busy = self.ambient_busy
        with self._lock:
            self.session, self.service = session, service
            self._gen_stop = threading.Event()
        for tap in list(self.audio_taps):  # after publishing the session: see tap()
            session.add_tap(tap)
        self.bind, token = api_settings(section)
        self._open_listener(token)
        if ambient.s.enabled:
            try:
                service.handle("POST", "/ambient/enable", {})
            except Exception as exc:  # noqa: BLE001
                logger.warning("ambient recording not started: %s", getattr(exc, "message", exc))
        logger.info("recorder ready (audio in %s)", cfg.get_output_dir())

    def _open_listener(self, token: str) -> None:
        if not self.bind:
            return
        from pawnai_recorder.server.http import RecorderHTTPServer, parse_bind

        try:
            host, port = parse_bind(self.bind)
            httpd = RecorderHTTPServer((host, port), self.service, token)
        except (ValueError, OSError) as exc:
            logger.warning("recorder API not opened on %s: %s", self.bind, exc)
            return
        self._httpd = httpd
        threading.Thread(target=httpd.serve_forever, name="pawn-recorder-http", daemon=True).start()
        logger.info("recorder API on http://%s:%s", *httpd.server_address[:2])

    def _teardown(self) -> None:
        with self._lock:
            session, httpd = self.session, self._httpd
            self._gen_stop.set()
            self.session = self.service = None
            self._httpd = None
        if httpd is not None:
            httpd.stopping.set()
            httpd.shutdown()
            httpd.server_close()
        ambient = getattr(session, "ambient", None) if session is not None else None
        if ambient is not None:
            try:
                ambient.shutdown()
            except Exception:
                logger.exception("ambient stop failed")
        if session is not None:
            try:
                session.close()  # stops an open take (we are its audio thread)
            except Exception:
                logger.exception("recorder close failed")

    def _audio_loop(self) -> None:
        try:
            self._build()
            self.error = None
        except Exception as exc:
            self.error = str(exc)
            logger.exception("recorder failed to start")
            return
        try:
            while not self._stop.is_set():
                session = self.session
                session.drain_audio_ops()
                if self._reload.is_set() and not session.is_recording:
                    logger.warning("recorder settings changed: reloading the recorder")
                    self._teardown()
                    self._build()
                    continue
                self._stop.wait(0.05)
        except Exception as exc:
            self.error = str(exc)
            logger.exception("recorder audio loop failed")
        finally:
            self._teardown()

    def tap(self, fn: Any) -> None:
        """Send every take's audio to ``fn``, now and after each reload."""
        self.audio_taps.append(fn)
        session = self.session
        if session is not None:  # already built (adding twice is harmless)
            session.add_tap(fn)

    # ------------------------------------------------------------------ used by the client

    def current(self) -> tuple[Any, threading.Event]:
        with self._lock:
            if self.service is None:
                msg = self.error or "recorder is starting"
                raise RecorderError(0, f"recorder not ready: {msg}")
            return self.service, self._gen_stop


class LocalRecorderClient:
    """:class:`~.client.RecorderClient` look-alike that calls the in-process service."""

    def __init__(self, host: RecorderHost) -> None:
        self.host = host
        self.token = ""  # kept for recorder_routes' token sync; unused here

    def call(self, method: str, path: str, body: Optional[dict] = None, timeout: Optional[float] = None) -> dict:
        from pawnai_recorder.server.service import ApiError

        service, _ = self.host.current()
        try:
            _status, payload = service.handle(method, path, body)
        except ApiError as exc:
            raise RecorderError(exc.status, exc.message, {"error": exc.message}) from exc
        except RecorderError:
            raise
        except Exception as exc:
            logger.exception("recorder %s %s failed", method, path)
            raise RecorderError(500, str(exc), {"error": str(exc)}) from exc
        if isinstance(_status, int) and _status >= 400:
            message = str(payload.get("error") or f"recorder error {_status}")
            raise RecorderError(_status, message, payload)
        return payload

    # Same helpers as RecorderClient.
    def status(self) -> dict:
        return self.call("GET", "/status")

    def start(
        self,
        label: Optional[str] = None,
        sink: Optional[str] = None,
        device_id: Optional[int] = None,
    ) -> dict:
        return self.call("POST", "/sessions/start", start_body(label, sink, device_id))

    def sessions(self) -> dict:
        return self.call("GET", "/sessions")

    def devices(self) -> dict:
        return self.call("GET", "/devices")

    def sinks(self) -> dict:
        return self.call("GET", "/sinks")

    def capture(self) -> dict:
        """``{defaults: {sink, device_id}, combined: {...}}``"""
        return self.call("GET", "/capture")

    def combined(self, action: Optional[str] = None, body: Optional[dict] = None) -> dict:
        if action is None:
            return self.call("GET", "/capture/combined")
        return self.call("POST", f"/capture/combined/{action}", body or {})

    def stop(self) -> dict:
        return self.call("POST", "/sessions/stop", {})

    def flush(self) -> dict:
        return self.call("POST", "/sessions/flush", {})

    def note(self, text: str) -> dict:
        return self.call("POST", "/sessions/notes", {"text": text})

    def screenshot(self) -> dict:
        return self.call("POST", "/sessions/screenshot", {})

    def ambient(
        self,
        action: Optional[str] = None,
        cid: Optional[str] = None,
        label: Optional[str] = None,
        source: Optional[str] = None,
    ) -> dict:
        return self.call(*ambient_request(action, cid, label, source))

    def events(self, timeout: float = 30.0) -> Iterator[tuple[str, dict]]:
        """Snapshots and levels straight from the session; ends when the host reloads or stops.

        Keepalives come out as ``("ping", {})`` so a consumer loop gets a chance to
        notice its own stop flag.
        """
        from pawnai_recorder.server.http import iter_events

        service, gen_stop = self.host.current()
        for name, payload in iter_events(service.session, gen_stop, keepalive_s=min(timeout, 5.0)):
            yield (name or "ping"), payload
