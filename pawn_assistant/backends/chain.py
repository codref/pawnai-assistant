"""Ordered backend chain with breaker-based skipping (Android ``Router.chain``)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar

from pawn_assistant.backends.breaker import CircuitBreaker
from pawn_assistant.backends.edge_client import EdgeError

logger = logging.getLogger(__name__)

T = TypeVar("T")


class Backend(Protocol):
    id: str

    def unavailable(self) -> str | None:
        """Cheap (no network) reason this backend can't be tried now, else ``None``."""


class NoBackend(RuntimeError):
    """Every backend in the chain was skipped or failed."""


@dataclass
class ChainStatus:
    last_used: str | None = None
    skipped: list[str] = field(default_factory=list)
    last_error: str | None = None


class RemoteGate:
    """``unavailable()`` + breaker bookkeeping for one remote role (llm / tts / asr).

    An unreachable server trips the server-wide key, so every role skips it.
    Any other failure (a slow or broken model) trips only this role's key, so a
    timed-out phrasing model doesn't push TTS and ASR onto the local models.
    """

    def __init__(
        self,
        client: Any,
        breaker: CircuitBreaker,
        *,
        down_unreachable_s: float,
        down_error_s: float,
        role: str = "",
    ) -> None:
        self.client = client
        self.breaker = breaker
        self.down_unreachable_s = down_unreachable_s
        self.down_error_s = down_error_s
        self.role = role
        self.on_trip: list[Callable[[str], None]] = []

    @property
    def server_key(self) -> str:
        return getattr(self.client, "server_url", "") or "remote"

    @property
    def key(self) -> str:
        return f"{self.server_key}#{self.role}" if self.role else self.server_key

    def unavailable(self) -> str | None:
        if not getattr(self.client, "configured", False):
            return "no server configured"
        return self.breaker.open(self.server_key) or (self.breaker.open(self.key) if self.role else None)

    def failed(self, exc: EdgeError) -> None:
        down = self.down_unreachable_s if exc.unreachable else self.down_error_s
        self.breaker.trip(self.server_key if exc.unreachable else self.key, str(exc), down)
        logger.warning("remote %s down for %.0f s: %s", self.role or "server", down, exc)
        for fn in self.on_trip:
            try:
                fn(str(exc))
            except Exception:
                logger.exception("breaker trip hook failed")

    def ok(self) -> None:
        self.breaker.reset(self.server_key)
        self.breaker.reset(self.key)


class Chain:
    def __init__(self, backends: list[Any], name: str = "") -> None:
        self.backends = list(backends)
        self.name = name
        self.status = ChainStatus()
        self._lock = threading.Lock()

    def available(self) -> list[Any]:
        return [b for b in self.backends if b.unavailable() is None]

    def first(self) -> Any | None:
        for b in self.backends:
            if b.unavailable() is None:
                return b
        return None

    def run(self, op: Callable[[Any], T]) -> T:
        skipped: list[str] = []
        last_exc: BaseException | None = None
        for backend in self.backends:
            why = backend.unavailable()
            if why is not None:
                skipped.append(f"{backend.id}: {why}")
                continue
            try:
                result = op(backend)
            except EdgeError as exc:
                gate = getattr(backend, "gate", None)
                if gate is not None:
                    gate.failed(exc)
                skipped.append(f"{backend.id}: {exc}")
                last_exc = exc
                continue
            gate = getattr(backend, "gate", None)
            if gate is not None:
                gate.ok()
            with self._lock:
                self.status = ChainStatus(last_used=backend.id, skipped=skipped)
            if skipped:
                logger.info("%s answered by %s (skipped %s)", self.name or "chain", backend.id, "; ".join(skipped))
            return result
        with self._lock:
            self.status = ChainStatus(last_used=None, skipped=skipped, last_error=str(last_exc or "") or None)
        raise NoBackend(f"{self.name or 'chain'}: no backend answered ({'; '.join(skipped) or 'empty chain'})")

    def describe(self) -> dict[str, Any]:
        return {
            "order": [b.id for b in self.backends],
            "unavailable": {b.id: b.unavailable() for b in self.backends if b.unavailable()},
            "last_used": self.status.last_used,
            "skipped": list(self.status.skipped),
        }
