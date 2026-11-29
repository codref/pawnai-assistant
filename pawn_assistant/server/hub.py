"""WebSocket fan-out with per-client protocol version and meter subscription.

The wake loop publishes ``meter`` at ``meter_hz`` (fast fields only) and ``status``
when the slow fields change. Each client then gets:

* ``meter`` every time when it asked for ``"fast"`` or PAWN is not ``IDLE``;
  otherwise at most ``idle_meter_hz``.
* protocol 2: ``status`` as its own message.
* protocol 1 (a client that never sent ``subscribe``, e.g. an old HUD): no
  ``status`` message; each ``meter`` it gets is merged with the last status, which is
  the v1 meter shape.

Everything else (events, ui, commands, gain) goes to every client unchanged.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from fastapi import WebSocket

PROTOCOL_VERSION = 2
METER_MODES = ("slow", "fast")


@dataclass
class Client:
    ws: WebSocket
    protocol: int = 1
    meter: str = "slow"
    next_meter_at: float = 0.0
    sent: dict[str, int] = field(default_factory=dict)  # message type -> count (diagnostics)


class Hub:
    """Broadcast JSON messages to connected HUD clients."""

    def __init__(
        self,
        *,
        idle_meter_hz: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clients: dict[int, Client] = {}
        self._lock = asyncio.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._idle_interval = 1.0 / idle_meter_hz if idle_meter_hz > 0 else 0.0
        self._clock = clock
        self.last_status: dict[str, Any] = {}

    def set_idle_meter_hz(self, hz: float) -> None:
        self._idle_interval = 1.0 / hz if hz > 0 else 0.0

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    @property
    def clients(self) -> list[Client]:
        return list(self._clients.values())

    async def connect(self, ws: WebSocket) -> Client:
        await ws.accept()
        return await self.add(ws)

    async def add(self, ws: WebSocket) -> Client:
        """Register an accepted socket (after its ``hello``, so nothing overtakes it)."""
        client = Client(ws)
        async with self._lock:
            self._clients[id(ws)] = client
        return client

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.pop(id(ws), None)

    async def subscribe(self, client: Client, msg: dict[str, Any]) -> None:
        """Client → server ``{"type":"subscribe","protocol":2,"meter":"slow"|"fast"}``."""
        try:
            protocol = int(msg.get("protocol", client.protocol))
        except (TypeError, ValueError):
            protocol = client.protocol
        upgraded = protocol >= 2 and client.protocol < 2
        client.protocol = max(1, min(protocol, PROTOCOL_VERSION))
        meter = msg.get("meter")
        if meter in METER_MODES:
            if meter != client.meter:
                client.next_meter_at = 0.0  # switch takes effect on the next meter
            client.meter = meter
        if upgraded and self.last_status:
            # The client now expects slow fields on their own: give it the current set.
            await self._send(client, json.dumps(self.last_status), "status")

    def publish_threadsafe(self, payload: dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or not loop.is_running():
            return
        asyncio.run_coroutine_threadsafe(self.publish(payload), loop)

    async def publish(self, payload: dict[str, Any]) -> None:
        kind = payload.get("type")
        if kind == "meter":
            await self._publish_meter(payload)
        elif kind == "status":
            self.last_status = dict(payload)
            data = json.dumps(payload)
            await self._fan_out(lambda c: data if c.protocol >= 2 else None, "status")
        else:
            await self._broadcast(payload)

    async def _publish_meter(self, payload: dict[str, Any]) -> None:
        now = self._clock()
        awake = payload.get("state") != "IDLE"
        v2: Optional[str] = None
        v1: Optional[str] = None

        def pick(c: Client) -> Optional[str]:
            nonlocal v2, v1
            if not (awake or c.meter == "fast" or now >= c.next_meter_at):
                return None
            c.next_meter_at = now + self._idle_interval
            if c.protocol >= 2:
                if v2 is None:
                    v2 = json.dumps(payload)
                return v2
            if v1 is None:
                merged = {k: v for k, v in self.last_status.items() if k != "type"}
                merged.update(payload)
                v1 = json.dumps(merged)
            return v1

        await self._fan_out(pick, "meter")

    async def _broadcast(self, payload: dict[str, Any]) -> None:
        data = json.dumps(payload)
        await self._fan_out(lambda _c: data, str(payload.get("type") or "?"))

    async def _fan_out(self, pick: Callable[[Client], Optional[str]], kind: str) -> None:
        async with self._lock:
            clients = list(self._clients.values())
        for client in clients:
            data = pick(client)
            if data is not None:
                await self._send(client, data, kind)

    async def _send(self, client: Client, data: str, kind: str) -> None:
        try:
            await client.ws.send_text(data)
        except Exception:
            await self.disconnect(client.ws)
            return
        client.sent[kind] = client.sent.get(kind, 0) + 1
