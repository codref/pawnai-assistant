"""Browser Origin check for the HUD server.

WebSockets are not covered by CORS, so without this any web page open in the user's
browser could connect to ``ws://127.0.0.1:<port>/ws`` and toggle commands or drive
widgets. Requests without an ``Origin`` header (curl, Python clients, tests) are not
from a web page and are allowed.
"""

from __future__ import annotations

from typing import Iterable, Optional

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]")
_WILDCARD_HOSTS = ("", "0.0.0.0", "::", "[::]")
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _bracket(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def allowed_origins(host: str, port: int, extra: Iterable[str] = ()) -> frozenset[str]:
    hosts = list(LOOPBACK_HOSTS)
    if host not in _WILDCARD_HOSTS:
        hosts.append(_bracket(host))
    out = {f"{scheme}://{h}:{port}" for h in hosts for scheme in ("http", "https")}
    out.update(str(o).rstrip("/").lower() for o in extra if o)
    return frozenset(o.lower() for o in out)


def origin_allowed(origin: Optional[str], allowed: frozenset[str]) -> bool:
    if origin is None:
        return True
    return origin.strip().rstrip("/").lower() in allowed
