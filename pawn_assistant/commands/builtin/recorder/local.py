"""The recorder hosted inside ``pawn-assistant serve`` (``commands.recorder.mode: embedded``).

:class:`RecorderHost` owns one :class:`~pawnai_recorder.core.session.RecordingSession`
and its control plane (:class:`~pawnai_recorder.server.service.RecorderService`), plus:

* a ``pawn-recorder-audio`` thread that opens and closes PortAudio (the session's
  audio owner, the job the main thread does in ``pawnai-recorder serve``);
* the loopback HTTP API on ``commands.recorder.bind`` (default 127.0.0.1:8765) so
  the Obsidian plugin and other local clients keep working unchanged.

Saving the recorder settings asks for a restart; here the host reloads itself
(new session, new listener) as soon as no take is running, without restarting PAWN.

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

from .client import RecorderError

logger = logging.getLogger(__name__)

DEFAULT_BIND = "127.0.0.1:8765"
CONFIG_CANDIDATES = (
    Path("pawn-recorder.yaml"),
    Path("~/.config/pawn-assistant/recorder.yaml"),
)


def resolve_config(path: Optional[str]) -> Path:
    """``commands.recorder.config``, else ``./pawn-recorder.yaml``, else ``~/.config/pawn-assistant/recorder.yaml``.

    The first candidate that exists wins. With nothing found, the user-level path is
    returned (the settings UI creates it on first save).
    """
    if path:
        return Path(os.path.expanduser(str(path))).resolve()
    for cand in CONFIG_CANDIDATES:
        full = Path(os.path.expanduser(str(cand)))
        if full.is_file():
            return full.resolve()
    return Path(os.path.expanduser(str(CONFIG_CANDIDATES[-1])))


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

    def __init__(self, config_path: Path, bind: str = DEFAULT_BIND) -> None:
        self.config_path = Path(config_path)
        self.bind = bind or ""
        self.session: Any = None
        self.service: Any = None
        self.settings: Any = None
        self._httpd: Any = None
        self._stop = threading.Event()  # whole host
        self._gen_stop = threading.Event()  # current generation (reload ends its event streams)
        self._audio_thread: Optional[threading.Thread] = None
        self._lock = threading.RLock()
        self.error: Optional[str] = None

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

    def _build(self) -> None:
        """New session + service + listener from the YAML. Runs on the audio thread."""
        from pawnai_recorder.core.config import AppConfig
        from pawnai_recorder.server.runtime import build_session
        from pawnai_recorder.server.service import RecorderService
        from pawnai_recorder.server.settings import RecorderSettings

        cfg = AppConfig(self.config_path) if self.config_path.is_file() else AppConfig()
        if not self.config_path.is_file():
            logger.warning("recorder: no config at %s, using defaults", self.config_path)
        session = build_session(cfg)
        session.bind_audio_thread()
        session.request_quit = None
        settings = RecorderSettings(self.config_path, is_recording=lambda: session.is_recording)
        service = RecorderService(session, cfg.get_log_path(cfg.get_output_dir()), settings=settings)
        with self._lock:
            self.session, self.service, self.settings = session, service, settings
            self._gen_stop = threading.Event()
        self._open_listener(cfg.get_api_token())
        logger.info("recorder ready (config %s, audio in %s)", self.config_path, cfg.get_output_dir())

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
            self.session = self.service = self.settings = None
            self._httpd = None
        if httpd is not None:
            httpd.stopping.set()
            httpd.shutdown()
            httpd.server_close()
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
                session, settings = self.session, self.settings
                session.drain_audio_ops()
                if settings.restart_requested.is_set() and not session.is_recording:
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

    def start(self, label: Optional[str] = None) -> dict:
        return self.call("POST", "/sessions/start", {"session_label": label} if label else {})

    def stop(self) -> dict:
        return self.call("POST", "/sessions/stop", {})

    def flush(self) -> dict:
        return self.call("POST", "/sessions/flush", {})

    def note(self, text: str) -> dict:
        return self.call("POST", "/sessions/notes", {"text": text})

    def screenshot(self) -> dict:
        return self.call("POST", "/sessions/screenshot", {})

    def events(self, timeout: float = 30.0) -> Iterator[tuple[str, dict]]:
        """Snapshots and levels straight from the session; ends when the host reloads or stops.

        Keepalives come out as ``("ping", {})`` so a consumer loop gets a chance to
        notice its own stop flag.
        """
        from pawnai_recorder.server.http import iter_events

        service, gen_stop = self.host.current()
        for name, payload in iter_events(service.session, gen_stop, keepalive_s=min(timeout, 5.0)):
            yield (name or "ping"), payload
