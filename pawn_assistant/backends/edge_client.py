"""Stateless pawn-server "edge" calls (stdlib only).

Protocol (pawnai ``docs/EDGE_PROTOCOL.md``):

* ``POST /v1/pawn/edge/intent`` ``{system, text, schema, model?}`` → ``{content, model, ms}``
* ``POST /v1/pawn/edge/phrase`` ``{messages, temperature, top_p, max_tokens, stop?, model?}``
  → SSE ``delta {text}`` … ``done {model}`` | ``error {message}``
* ``POST /v1/pawn/edge/asr`` multipart ``file`` (16 kHz WAV), ``language``, ``prompt``, ``model``,
  ``languages`` (comma list: language ID restricted to these), ``prompts`` (JSON per language)
  → ``{text, ms, model, language?, language_prob?}``
* ``POST /v1/pawn/live/insights`` ``{text, summary, shown, event_id?, language?}``
  → ``{summary, topics, cards: [{kind, text, why, quote}], model, ms}``
* ``POST /v1/pawn/edge/warm`` ``{parts}`` → ``{ok}``
* ``POST /v1/audio/speech`` (existing, Kokoro) with ``response_format=pcm`` → s16le 24 kHz mono
* ``GET /v1/pawn/models`` (existing) — catalog ids to pick a model per role
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from typing import Any, Optional

from pawn_assistant.backends.config import Timeouts
from pawn_assistant.commands.builtin.pawn.client import USER_AGENT, iter_sse

logger = logging.getLogger(__name__)

SPEECH_SAMPLE_RATE = 24_000


class EdgeError(RuntimeError):
    """A remote call failed. ``unreachable`` → long cooldown; otherwise short."""

    def __init__(self, message: str, *, status: int = 0, unreachable: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.unreachable = unreachable


def _http_detail(exc: urllib.error.HTTPError) -> str:
    try:
        body = exc.read().decode("utf-8", "replace")
        detail = json.loads(body).get("detail")
        return detail if isinstance(detail, str) else json.dumps(detail)
    except Exception:  # noqa: BLE001
        return ""


class EdgeClient:
    def __init__(self, server_url: str, token: str = "", timeouts: Timeouts | None = None) -> None:
        self.server_url = server_url.rstrip("/")
        self.token = token
        self.timeouts = timeouts or Timeouts()

    @property
    def configured(self) -> bool:
        return bool(self.server_url)

    # ------------------------------------------------------------------ plumbing

    def _headers(self, accept: str, content_type: str | None = None) -> dict[str, str]:
        headers = {"Accept": accept, "User-Agent": USER_AGENT}
        if content_type:
            headers["Content-Type"] = content_type
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _open(self, method: str, path: str, body: bytes | None, headers: dict[str, str], timeout: float):
        if not self.configured:
            raise EdgeError("no server configured", unreachable=True)
        req = urllib.request.Request(f"{self.server_url}{path}", data=body, headers=headers, method=method)
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            detail = _http_detail(exc)
            # 404/405/501: this pawn-server has no edge endpoints (older build) — treat
            # like "unreachable" so it is skipped for the long cooldown.
            missing = exc.code in (404, 405, 501)
            raise EdgeError(
                f"HTTP {exc.code}" + (f": {detail}" if detail else ""), status=exc.code, unreachable=missing
            ) from exc
        except (urllib.error.URLError, ConnectionError) as exc:
            raise EdgeError(f"unreachable: {getattr(exc, 'reason', exc)}", unreachable=True) from exc
        except (TimeoutError, OSError) as exc:
            raise EdgeError(f"timeout: {exc}") from exc

    def _json(self, method: str, path: str, payload: dict | None, timeout: float) -> Any:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = self._headers("application/json", "application/json" if body is not None else None)
        resp = self._open(method, path, body, headers, timeout)
        try:
            with resp:
                return json.loads(resp.read().decode("utf-8") or "null")
        except (TimeoutError, OSError) as exc:
            raise EdgeError(f"timeout: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise EdgeError(f"bad JSON from {path}") from exc

    # ------------------------------------------------------------------ calls

    def health(self) -> float:
        """Round-trip ms to ``GET /health`` (no auth)."""
        t0 = time.perf_counter()
        self._json("GET", "/health", None, self.timeouts.json_s)
        return (time.perf_counter() - t0) * 1000.0

    def models(self) -> dict:
        """pawn-server catalog: ``{default, background, models: [{id, ...}]}``."""
        return self._json("GET", "/v1/pawn/models", None, self.timeouts.json_s) or {}

    def warm(
        self, parts: list[str], *, models: list[str] | None = None, asr_model: str = "", voice: str = ""
    ) -> None:
        """Ask the server to load what the next turn will use (returns at once).
        ``voice``: the reply voice, so an ``xtts:`` voice warms XTTS, not Kokoro."""
        payload: dict[str, Any] = {"parts": list(parts)}
        if models:
            payload["models"] = list(models)
        if asr_model:
            payload["asr_model"] = asr_model
        if voice:
            payload["voice"] = voice
        self._json("POST", "/v1/pawn/edge/warm", payload, self.timeouts.json_s)

    def intent(self, system: str, text: str, schema: dict, *, model: str = "") -> dict:
        payload: dict[str, Any] = {"system": system, "text": text, "schema": schema}
        if model:
            payload["model"] = model
        out = self._json("POST", "/v1/pawn/edge/intent", payload, self.timeouts.intent_s)
        if not isinstance(out, dict):
            raise EdgeError("bad intent reply")
        return out

    def insights(self, payload: dict[str, Any]) -> dict:
        """Topics and cards for the newest transcript of a running recording."""
        out = self._json("POST", "/v1/pawn/live/insights", payload, self.timeouts.json_s)
        if not isinstance(out, dict):
            raise EdgeError("bad insights reply")
        return out

    def phrase(self, messages: list[dict[str, str]], *, model: str = "", **sampling: Any) -> Iterator[str]:
        """Yield text deltas. Raises :class:`EdgeError` before the first one on failure.

        A stream that ends without any text is a failure too (a reasoning model
        that spent ``max_tokens`` thinking), so the caller can fall back.
        """
        payload: dict[str, Any] = {"messages": messages}
        payload.update({k: v for k, v in sampling.items() if v is not None})
        if model:
            payload["model"] = model
        body = json.dumps(payload).encode("utf-8")
        headers = self._headers("text/event-stream", "application/json")
        resp = self._open("POST", "/v1/pawn/edge/phrase", body, headers, self.timeouts.phrase_first_token_s)
        produced = False
        with resp:
            try:
                for event, data in iter_sse(iter(resp.readline, b"")):
                    if event == "delta":
                        text = str(data.get("text") or "")
                        if text:
                            produced = True
                            yield text
                    elif event == "error":
                        raise EdgeError(str(data.get("message") or "phrase error"))
                    elif event == "done":
                        break
            except (TimeoutError, OSError) as exc:
                raise EdgeError(f"timeout: {exc}") from exc
        if not produced:
            raise EdgeError(f"{model or 'remote model'} returned no text")

    def asr(
        self,
        wav: bytes,
        *,
        language: str = "",
        prompt: str = "",
        model: str = "",
        languages: str = "",
        prompts: Optional[dict[str, str]] = None,
    ) -> dict:
        """``languages`` = comma list the server restricts language ID to (no
        ``language``); ``prompts`` = JSON per-language prompt to decode with. The
        reply carries ``language`` / ``language_prob`` when the server supports it."""
        boundary = uuid.uuid4().hex
        parts: list[bytes] = []
        fields = (
            ("language", language),
            ("prompt", prompt),
            ("model", model),
            ("languages", languages),
            ("prompts", json.dumps(prompts, ensure_ascii=False) if prompts else ""),
        )
        for name, value in fields:
            if value:
                parts.append(
                    f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
                )
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="utt.wav"\r\n'
            "Content-Type: audio/wav\r\n\r\n".encode()
            + wav
            + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode())
        headers = self._headers("application/json", f"multipart/form-data; boundary={boundary}")
        resp = self._open("POST", "/v1/pawn/edge/asr", b"".join(parts), headers, self.timeouts.asr_s)
        try:
            with resp:
                out = json.loads(resp.read().decode("utf-8") or "{}")
        except (TimeoutError, OSError) as exc:
            raise EdgeError(f"timeout: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise EdgeError("bad ASR reply") from exc
        if not isinstance(out, dict):
            raise EdgeError("bad ASR reply")
        return out

    def speech(self, text: str, *, voice: str = "", speed: float = 1.0, language: str = "") -> bytes:
        """Kokoro on pawn-server → raw s16le mono PCM at :data:`SPEECH_SAMPLE_RATE`.
        An ``xtts:`` voice (``xtts:@Ana Florence``) is spoken by XTTS-v2 instead."""
        payload: dict[str, Any] = {"model": "kokoro", "input": text, "response_format": "pcm", "speed": speed}
        if voice:
            payload["voice"] = voice
        if language:
            payload["language"] = language
        body = json.dumps(payload).encode("utf-8")
        headers = self._headers("audio/pcm", "application/json")
        resp = self._open("POST", "/v1/audio/speech", body, headers, self.timeouts.tts_s)
        try:
            with resp:
                return resp.read()
        except (TimeoutError, OSError) as exc:
            raise EdgeError(f"timeout: {exc}") from exc
