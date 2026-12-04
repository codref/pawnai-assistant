"""What was said lately, whoever answered it.

One transcript for every reply backend: pawn-server turns and local-LLM
answers land here, so the local model answering offline knows what pawn just
said (and the HUD can tell them apart by ``source``). Cleared on "nuova
conversazione".
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Optional


@dataclass(frozen=True)
class Exchange:
    user: str
    reply: str
    source: str  # pawn | local | a command name
    at: float


class Dialog:
    def __init__(self, maxlen: int = 24, clock: Callable[[], float] = time.monotonic) -> None:
        self._items: deque[Exchange] = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self.clock = clock

    def add(self, user: str, reply: str, *, source: str) -> None:
        if not (user or "").strip() or not (reply or "").strip():
            return
        with self._lock:
            self._items.append(Exchange(user.strip(), reply.strip(), source, self.clock()))

    def recent(self, n: int, *, max_age_s: Optional[float] = None) -> list[Exchange]:
        """The last ``n`` exchanges, oldest first (younger than ``max_age_s``)."""
        if n <= 0:
            return []
        now = self.clock()
        with self._lock:
            items = [e for e in self._items if max_age_s is None or now - e.at <= max_age_s]
        return items[-n:]

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)
