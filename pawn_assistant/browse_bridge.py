"""Thin wrapper around the local OpenCode Browse CLI (``browse``).

Every call is ``browse <tool> --json '<args as JSON>'`` (multi-line ``--code``
is rejected by the CLI, so args always travel as JSON). Output is a JSON value,
possibly with a ``tab: <id>`` line before it and a summary (``Page: 1
navigation``) after it; plain text (``snapshot`` outlines) comes back as text.

Also the recipe hash rule and forbidden script names shared with pawn-server
(``tests/contracts/browse/hash.json``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

#: Names a recipe script may not use (pawnai contracts/browse/hash.json).
FORBIDDEN_IN_SCRIPT = (
    "context.",
    "context[",
    "newPage",
    "browse.",
    "browser.",
    "files.",
    "handoff(",
    "demonstrate(",
    "network.",
    "pageConsole",
    "webmcp",
    "require(",
    "import(",
)

#: ``execute`` code that returns the page's title, URL, visible text and links.
PAGE_TEXT = """const r = await page.evaluate(() => {
  const seen = new Set();
  const links = [];
  for (const a of document.querySelectorAll('a[href]')) {
    const href = a.href;
    if (!/^https?:/.test(href) || href.split('#')[0] === location.href.split('#')[0]) continue;
    const text = (a.innerText || a.getAttribute('aria-label') || a.title || '').replace(/\\s+/g, ' ').trim().slice(0, 120);
    if (!text || seen.has(href)) continue;
    seen.add(href);
    links.push([text, href]);
    if (links.length >= 200) break;
  }
  return {
    title: document.title,
    url: location.href,
    text: (document.body && document.body.innerText) || '',
    links,
  };
});
return r;"""

#: Links returned with page text (same cap as pawn-server's own browser).
MAX_LINKS = 120

_TAB_LINE = re.compile(r"^\s*tab:\s*(\S+)\s*$", re.IGNORECASE)


class BrowseError(RuntimeError):
    """A Browse call failed. ``code`` is one of the contract's error codes."""

    def __init__(self, message: str, code: str = "browse_error") -> None:
        super().__init__(message)
        self.code = code


@dataclass
class BrowseOutput:
    value: Any  # parsed JSON, or the text when stdout was not JSON
    tab: Optional[str] = None  # from a ``tab: <id>`` line
    raw: str = ""


def tab_value(tab: Any) -> Any:
    """Tab id as Browse wants it: numeric ids as ints, names (``work-mail``) as strings.

    Browse 0.2.x reads a string tab as a name the caller picked and refuses
    ``"450696464"``; pawn-server sends ids as strings, so convert on every call.
    """
    s = str(tab).strip()
    return int(s) if s.isdigit() else s


def clean_links(raw: Any, limit: int = MAX_LINKS) -> list[list[str]]:
    """``[[text, url], ...]``: http(s) only, non-empty text, deduplicated, page order."""
    out: list[list[str]] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict):
            text, url = item.get("text"), item.get("url") or item.get("href")
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            text, url = item[0], item[1]
        else:
            continue
        text = " ".join(str(text or "").split())[:120]
        url = str(url or "").strip()
        if not text or not url.lower().startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        out.append([text, url])
        if len(out) >= limit:
            break
    return out


def recipe_hash(script: str, start_url: str, origins: Any, read_only: Any) -> str:
    """The recipe fingerprint pawn-server and the device both compute."""
    payload = {
        "script": str(script or "").strip(),
        "start_url": str(start_url or ""),
        "origins": sorted(str(o) for o in (origins or [])),
        "read_only": bool(read_only),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def forbidden_names(script: str) -> list[str]:
    return [name for name in FORBIDDEN_IN_SCRIPT if name in (script or "")]


def parse_output(stdout: str) -> BrowseOutput:
    """First line starting with ``{`` or ``[`` → JSON (raw_decode from there); else text."""
    tab: Optional[str] = None
    lines = stdout.splitlines(keepends=True)
    offset = 0
    for line in lines:
        m = _TAB_LINE.match(line)
        if m and tab is None:
            tab = m.group(1)
        stripped = line.lstrip()
        if stripped.startswith(("{", "[")):
            start = offset + (len(line) - len(stripped))
            try:
                value, _end = json.JSONDecoder().raw_decode(stdout, start)
            except json.JSONDecodeError:
                pass
            else:
                return BrowseOutput(value, tab, stdout)
        offset += len(line)
    text = "\n".join(ln.rstrip("\n") for ln in lines if not _TAB_LINE.match(ln)).strip()
    return BrowseOutput(text, tab, stdout)


def error_message(stdout: str, stderr: str) -> str:
    """Last non-empty line of stderr (else stdout), without the ``browse: `` prefix."""
    for blob in (stderr, stdout):
        rows = [r.strip() for r in (blob or "").splitlines() if r.strip()]
        if rows:
            msg = rows[-1]
            if msg.lower().startswith("browse:"):
                msg = msg[len("browse:"):].strip()
            return msg
    return "browse failed"


def clean_text(text: str) -> str:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ")
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def clip(text: str, max_chars: int) -> dict[str, Any]:
    """``{text, chars, truncated}`` with ``chars`` the length before clipping."""
    n = len(text)
    max_chars = max(1, int(max_chars))
    return {"text": text[:max_chars], "chars": n, "truncated": n > max_chars}


def default_binary() -> str:
    found = shutil.which("browse")
    if found:
        return found
    return str(Path.home() / ".local" / "bin" / "browse")


Runner = Callable[[list[str], float], "subprocess.CompletedProcess[str]"]


def _subprocess_runner(argv: list[str], timeout_s: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, capture_output=True, text=True, timeout=timeout_s, env=os.environ.copy(), check=False
    )


class BrowseBridge:
    """Run Browse tools. ``runner`` is injectable for tests."""

    def __init__(self, binary: str = "", *, runner: Optional[Runner] = None, timeout_s: float = 30.0) -> None:
        self.binary = binary or default_binary()
        self.runner: Runner = runner or _subprocess_runner
        self.timeout_s = timeout_s
        self.mono: Callable[[], float] = time.monotonic
        self.sleep: Callable[[float], None] = time.sleep

    def call(self, tool: str, args: Optional[dict[str, Any]] = None, *, timeout_s: Optional[float] = None) -> BrowseOutput:
        args = dict(args or {})
        if args.get("tab") not in (None, ""):
            args["tab"] = tab_value(args["tab"])
        argv = [self.binary, tool, "--json", json.dumps(args, ensure_ascii=False)]
        return self._run(argv, timeout_s or self.timeout_s)

    def _run(self, argv: list[str], timeout_s: float) -> BrowseOutput:
        try:
            proc = self.runner(argv, timeout_s)
        except subprocess.TimeoutExpired as exc:
            raise BrowseError(f"browse {argv[1]} timed out after {timeout_s:.0f}s", "timeout") from exc
        except FileNotFoundError as exc:
            raise BrowseError(f"browse CLI not found at {self.binary}", "browse_not_running") from exc
        if proc.returncode != 0:
            msg = error_message(proc.stdout or "", proc.stderr or "")
            code = "browse_not_running" if "not connected" in msg.lower() else "browse_error"
            if "timed out" in msg.lower() or "timeout" in msg.lower():
                code = "timeout" if code == "browse_error" else code
            raise BrowseError(msg, code)
        return parse_output(proc.stdout or "")

    def status(self) -> dict[str, Any]:
        """``browse status --json``; ``{}`` when the CLI is missing or fails."""
        try:
            out = self._run([self.binary, "status", "--json"], 10.0)
        except BrowseError as exc:
            logger.debug("browse status: %s", exc)
            return {}
        return out.value if isinstance(out.value, dict) else {}

    def relay_down(self, status: dict[str, Any]) -> bool:
        """Status of a stopped relay: no ``connected`` key, ``relay.running`` false.

        Browse starts its relay lazily (on the first tool call), so ``status``
        alone never brings it up.
        """
        relay = status.get("relay")
        return "connected" not in status and isinstance(relay, dict) and relay.get("running") is False

    def wake(self) -> None:
        """Start the relay with a read-only call (``tabs list``)."""
        try:
            self.call("tabs", {"action": "list"}, timeout_s=15.0)
        except BrowseError as exc:
            logger.debug("browse wake: %s", exc)

    def connected(self, wait_s: float = 10.0) -> bool:
        """Browse is connected to a browser; wakes a stopped relay first.

        After the relay starts, the paired extension needs a few seconds to
        reconnect, so poll ``status`` for up to ``wait_s``.
        """
        status = self.status()
        if not self.relay_down(status):
            return bool(status.get("connected"))
        self.wake()
        deadline = self.mono() + wait_s
        while True:
            status = self.status()
            if status.get("connected"):
                return True
            if self.mono() >= deadline:
                return False
            self.sleep(1.0)
