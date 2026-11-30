"""Per-endpoint circuit breaker (port of the Android ``CircuitBreaker.kt``).

A failed remote is skipped for a fixed cooldown, then tried again passively on
the next turn. A success resets it. No background health checks.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class _Trip:
    reason: str
    until: float


class CircuitBreaker:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._trips: dict[str, _Trip] = {}
        self._lock = threading.Lock()

    def trip(self, key: str, reason: str, down_s: float) -> None:
        with self._lock:
            self._trips[key] = _Trip(reason=reason, until=self._clock() + max(0.0, down_s))

    def open(self, key: str) -> str | None:
        """Why ``key`` is skipped right now, or ``None`` when it may be tried."""
        with self._lock:
            trip = self._trips.get(key)
            if trip is None:
                return None
            left = trip.until - self._clock()
            if left <= 0:
                del self._trips[key]
                return None
            return f"{trip.reason}; retrying in {int(left + 0.999)} s"

    def reset(self, key: str) -> None:
        with self._lock:
            self._trips.pop(key, None)
