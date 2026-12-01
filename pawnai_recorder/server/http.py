"""Stdlib HTTP server bound to loopback.

Request threads call :class:`RecordingSession` methods, which queue PortAudio
open/close onto the main thread. :func:`serve` drains that queue.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Iterator, Optional, Tuple

ReadyCallback = Callable[[Tuple[str, int]], None]
from urllib.parse import urlsplit

from loguru import logger

from .service import ApiError, RecorderService
from .settings import RecorderSettings

LEVEL_INTERVAL_S = 0.25  # recorder input level (+ waveform peaks) on /events while recording
KEEPALIVE_S = 15.0

_MAX_BODY = 1_000_000
DEFAULT_BIND = "127.0.0.1:8765"


def parse_bind(bind: str) -> Tuple[str, int]:
    """Parse ``127.0.0.1:port``. Any other host is rejected."""
    host, sep, port_text = (bind or "").rpartition(":")
    if not sep or host != "127.0.0.1":
        raise ValueError("serve binds to 127.0.0.1 only, for example 127.0.0.1:8765")
    try:
        port = int(port_text)
    except ValueError as exc:
        raise ValueError("serve binds to 127.0.0.1 only, for example 127.0.0.1:8765") from exc
    if port < 1 or port > 65535:
        raise ValueError(f"port out of range: {port}")
    return host, port


def iter_events(
    session: object, stop: threading.Event, keepalive_s: float = KEEPALIVE_S
) -> Iterator[Tuple[Optional[str], dict]]:
    """``("snapshot", …)`` on every session change, ``("level", …)`` while recording,
    ``("ambient_level", …)`` while ambient listens with its meter on.

    ``(None, {})`` is a keepalive after *keepalive_s* of silence. Ends when *stop*
    is set or the consumer closes the generator. Shared by ``GET /events`` and the
    in-process client PAWN uses.
    """
    changed = threading.Event()
    changed.set()  # first snapshot right away

    def on_change() -> None:
        changed.set()

    session.subscribe(on_change)
    last_write = time.monotonic()
    next_level = 0.0
    cursor = -1  # first level after subscribing sends the buffered envelope
    amb_cursor = -1
    try:
        while not stop.is_set():
            fired = changed.wait(timeout=0.1)
            now = time.monotonic()
            if fired:
                changed.clear()
                time.sleep(0.05)  # coalesce bursts (chunk save + upload)
                changed.clear()
                yield "snapshot", session.snapshot()
                last_write = now
            elif session.is_recording and now >= next_level:
                next_level = now + LEVEL_INTERVAL_S
                level: dict = {"db": round(float(session.db_level()), 1)}
                peaks_since = getattr(session, "level_peaks_since", None)
                if peaks_since is not None:
                    cursor, peaks = peaks_since(cursor)
                    level["peaks"] = peaks[-4 * 20:]  # at most the last few seconds
                yield "level", level
                last_write = now
            elif _ambient_metering(session) and now >= next_level:
                next_level = now + LEVEL_INTERVAL_S
                amb = session.ambient
                amb_cursor, peaks = amb.level_trace.since(amb_cursor)
                yield "ambient_level", {"db": round(float(amb.level_db), 1), "peaks": peaks[-4 * 20:]}
                last_write = now
            elif now - last_write >= keepalive_s:
                yield None, {}
                last_write = now
    finally:
        session.unsubscribe(on_change)


def _ambient_metering(session: object) -> bool:
    amb = getattr(session, "ambient", None)
    return bool(amb is not None and getattr(amb, "meter", False) and getattr(amb, "enabled", False))


class RecorderHTTPServer(ThreadingHTTPServer):
    """Threading server that shares one :class:`RecorderService`."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: Tuple[str, int], service: RecorderService, token: str) -> None:
        super().__init__(address, RecorderHandler)
        self.service = service
        self.token = token or ""
        self.stopping = threading.Event()


class RecorderHandler(BaseHTTPRequestHandler):
    """JSON routes for session control and the recording catalog."""

    protocol_version = "HTTP/1.1"
    server: RecorderHTTPServer

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PATCH(self) -> None:  # noqa: N802
        self._dispatch("PATCH")

    def log_message(self, fmt: str, *args: object) -> None:
        logger.debug(fmt, *args)

    def _dispatch(self, method: str) -> None:
        try:
            path = urlsplit(self.path).path
            if path != "/health":
                self._check_auth()
            if method == "GET" and path == "/events":
                self._events()
                return
            body = self._read_json() if method in ("POST", "PATCH") else None
            status, payload = self.server.service.handle(method, path, body)
            self._send(status, payload)
        except ApiError as exc:
            self._send(exc.status, {"error": exc.message})
        except Exception as exc:
            logger.exception("recorder request failed")
            self._send(500, {"error": str(exc)})

    def _events(self) -> None:
        """Server-sent events: ``snapshot`` on every session change, ``level`` while recording.

        One thread per subscriber (ThreadingHTTPServer). The stream ends when the
        client goes away or the server stops.
        """
        session = self.server.service.session
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for event, payload in iter_events(session, self.server.stopping):
                if event is None:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                else:
                    self._sse(event, payload)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _sse(self, event: str, payload: dict) -> None:
        data = json.dumps(payload, default=str)
        self.wfile.write(f"event: {event}\ndata: {data}\n\n".encode("utf-8"))
        self.wfile.flush()

    def _check_auth(self) -> None:
        token = self.server.token
        if not token:
            return
        header = self.headers.get("Authorization", "")
        if header != f"Bearer {token}":
            raise ApiError(401, "unauthorized")

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length < 0 or length > _MAX_BODY:
            raise ApiError(400, "body too large")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiError(400, "invalid JSON") from exc
        if not isinstance(parsed, dict):
            raise ApiError(400, "JSON body must be an object")
        return parsed

    def _send(self, status: int, payload: dict) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


def make_server(
    session: object,
    log_path: Path,
    host: str,
    port: int,
    token: str = "",
    list_devices: Optional[Callable[[], list]] = None,
    list_sinks: Optional[Callable[[], list]] = None,
    settings: Optional[RecorderSettings] = None,
    capture: Optional[dict] = None,
) -> RecorderHTTPServer:
    """Build a server. Call :meth:`serve_forever` from a background thread."""
    service = RecorderService(
        session,
        log_path,
        list_devices=list_devices,
        list_sinks=list_sinks,
        settings=settings,
        capture=capture,
    )
    return RecorderHTTPServer((host, port), service, token)


def serve(
    session: object,
    log_path: Path,
    host: str,
    port: int,
    token: str = "",
    stop: Optional[threading.Event] = None,
    ready: Optional[ReadyCallback] = None,
    settings: Optional[RecorderSettings] = None,
    capture: Optional[dict] = None,
) -> bool:
    """Listen until *stop* is set, draining audio ops on this thread.

    Returns True when it stopped because saved settings asked for a restart (the
    caller re-executes the process); that waits until no take is running.
    """
    restart = False
    httpd = make_server(session, log_path, host, port, token, settings=settings, capture=capture)
    worker = threading.Thread(
        target=httpd.serve_forever,
        name="recorder-http",
        daemon=True,
    )
    worker.start()
    bound = httpd.server_address
    logger.info("pawnai-recorder listening on http://{}:{}", bound[0], bound[1])
    if ready is not None:
        ready((str(bound[0]), int(bound[1])))
    try:
        while stop is None or not stop.is_set():
            session.drain_audio_ops()
            if (
                settings is not None
                and settings.restart_requested.is_set()
                and not getattr(session, "is_recording", False)
            ):
                logger.warning("settings changed: restarting the recorder service")
                restart = True
                break
            if stop is None:
                time.sleep(0.05)
            else:
                stop.wait(0.05)
    finally:
        httpd.stopping.set()
        httpd.shutdown()
        httpd.server_close()
        close = getattr(session, "close", None)
        if close is not None:
            close()
    return restart
