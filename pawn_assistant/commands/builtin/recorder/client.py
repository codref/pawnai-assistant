"""Tiny client for ``pawnai-recorder serve`` (stdlib only): JSON calls and the SSE stream."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Iterator, Optional


class RecorderError(Exception):
    def __init__(self, status: int, message: str, payload: Optional[dict] = None) -> None:
        super().__init__(message)
        self.status = status  # 0 = not reachable
        self.message = message
        self.payload = payload or {}


def start_body(label: Optional[str], sink: Optional[str], device_id: Optional[int]) -> dict:
    """``/sessions/start`` body. ``session_label`` is always sent (null = auto name);
    a source is sent only when chosen, so the recorder falls back to ``capture.*``."""
    body: dict = {"session_label": (label or "").strip() or None}
    if sink:
        body["sink"] = sink
    elif device_id is not None:
        body["device_id"] = int(device_id)
    return body


def ambient_request(
    action: Optional[str], cid: Optional[str], label: Optional[str], source: Optional[str] = None
) -> tuple:
    """``(method, path, body)`` for the ambient routes.

    No action = status; ``enable`` / ``disable``; ``cut`` (optional ``label``);
    ``sources`` (list); ``source`` (switch to *source*); with *cid*: ``promote`` /
    ``discard`` / ``rename`` (``label`` for promote and rename).
    """
    if action is None:
        return "GET", "/ambient", None
    if action == "sources":
        return "GET", "/ambient/sources", None
    if action == "source":
        return "POST", "/ambient/source", {"source": source or ""}
    if action in ("meter_on", "meter_off"):
        return "POST", "/ambient/meter", {"on": action == "meter_on"}
    if action == "cut":
        return "POST", "/ambient/cut", {"label": label} if label else {}
    if cid is None:
        return "POST", f"/ambient/{action}", {}
    body = {"label": label} if label else {}
    return "POST", f"/ambient/candidates/{cid}/{action}", body


class RecorderClient:
    def __init__(self, url: str = "http://127.0.0.1:8765", token: str = "", timeout: float = 5.0) -> None:
        self.url = url.rstrip("/")
        self.token = token or ""
        self.timeout = timeout

    def _req(self, method: str, path: str, body: Optional[dict] = None) -> urllib.request.Request:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return urllib.request.Request(self.url + path, data=data, headers=headers, method=method)

    def call(self, method: str, path: str, body: Optional[dict] = None, timeout: Optional[float] = None) -> dict:
        try:
            with urllib.request.urlopen(self._req(method, path, body), timeout=timeout or self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                payload = json.loads(raw) if raw else {}
            except ValueError:
                payload = {"error": raw}
            raise RecorderError(exc.code, str(payload.get("error") or exc.reason), payload) from exc
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise RecorderError(0, f"recorder not reachable: {exc}") from exc

    # ------------------------------------------------------------------ sessions

    def status(self) -> dict:
        return self.call("GET", "/status")

    def start(
        self,
        label: Optional[str] = None,
        sink: Optional[str] = None,
        device_id: Optional[int] = None,
    ) -> dict:
        """Begin a take. No label = auto-generated name; a past label adds to that session."""
        return self.call("POST", "/sessions/start", start_body(label, sink, device_id), timeout=30)

    def stop(self) -> dict:
        return self.call("POST", "/sessions/stop", {}, timeout=120)

    def flush(self) -> dict:
        return self.call("POST", "/sessions/flush", {}, timeout=60)

    def note(self, text: str) -> dict:
        return self.call("POST", "/sessions/notes", {"text": text})

    def screenshot(self) -> dict:
        return self.call("POST", "/sessions/screenshot", {}, timeout=30)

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
        """combined_io status (no action) or create/recreate/remove/persist/unpersist."""
        if action is None:
            return self.call("GET", "/capture/combined")
        return self.call("POST", f"/capture/combined/{action}", body or {}, timeout=30)

    def ambient(
        self,
        action: Optional[str] = None,
        cid: Optional[str] = None,
        label: Optional[str] = None,
        source: Optional[str] = None,
    ) -> dict:
        method, path, body = ambient_request(action, cid, label, source)
        return self.call(method, path, body, timeout=30)

    # ------------------------------------------------------------------ events

    def events(self, timeout: float = 30.0) -> Iterator[tuple[str, dict]]:
        """Yield ``(event, payload)`` from ``GET /events`` until the stream ends.

        ``timeout`` bounds the wait for each line; the recorder pings every 15 s.
        """
        try:
            resp = urllib.request.urlopen(self._req("GET", "/events"), timeout=timeout)
        except urllib.error.HTTPError as exc:
            raise RecorderError(exc.code, str(exc.reason)) from exc
        except (urllib.error.URLError, OSError) as exc:
            raise RecorderError(0, f"recorder not reachable: {exc}") from exc
        with resp:
            name, data = "message", []
            for raw in resp:
                line = raw.decode("utf-8").rstrip("\r\n")
                if not line:
                    if data:
                        try:
                            yield name, json.loads("\n".join(data))
                        except ValueError:
                            pass
                    name, data = "message", []
                elif line.startswith(":"):
                    continue
                elif line.startswith("event:"):
                    name = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].strip())
