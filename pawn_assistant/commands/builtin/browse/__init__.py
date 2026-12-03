"""Lend my browser to Pawn: run pawn-server's browse tools on this desktop.

pawn-server sends ``browse_read`` / ``browse_act`` / ``browse_run`` over the
device command channel (see the ``device`` plugin); this plugin runs them
against the local OpenCode Browse install (``browse`` CLI + extension), so
Pawn can use the user's own browser and logins. Contract: pawnai
``contracts/browse`` (copied to ``tests/contracts/browse``).

The laptop is the gatekeeper — the server may be compromised or fed a
malicious page, and this browser holds real logins:

* the module is **off by default**; its MODULES toggle is the "Lend my
  browser to Pawn" switch (persisted). Off → browse tools are not advertised
  and every browse command is answered ``denied`` / ``user_denied``;
* only tabs this plugin opened for Pawn can be driven;
* every open needs a non-empty ``allowed_origins`` and passes the local
  allow/deny host lists;
* ``click`` / ``fill`` / ``type`` / ``press`` / ``select`` ask the user on the
  HUD (Allow / Allow on this site / Deny, ~25 s → deny) unless the host is
  trusted; nothing is ever typed into a password field;
* recipes run only once their hash is approved on this machine
  (``~/.config/pawn-assistant/approved-recipes.json``).
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from pawn_assistant.browse_bridge import (
    PAGE_TEXT,
    BrowseBridge,
    BrowseError,
    clean_links,
    clean_text,
    clip,
    forbidden_names,
    recipe_hash,
)
from pawn_assistant.commands.base import Command, CommandContext

logger = logging.getLogger(__name__)

BROWSE_TOOLS = ("browse_read", "browse_act", "browse_run")
CONFIRM_OPS = {"click", "fill", "type", "press", "select"}
DEFAULT_MAX_CHARS = 12000
DONE_MAX_CHARS = 1500
GROUP = "pawn"

_OPENED_TAB = re.compile(r"Opened tab (\S+?),? but loading", re.IGNORECASE)
_TAB_GONE = re.compile(r"no (such )?tab|unknown tab|tab \S+ (not found|is closed|closed|gone)", re.IGNORECASE)
_PASSWORD = re.compile(
    r"password|passwd|passcode|\bpwd\b|\bpin\b|passwort|contrase|mot de passe|parola d.ordine|one.time code|\botp\b",
    re.IGNORECASE,
)


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "pawn-assistant"


def host_of(url: str) -> str:
    try:
        return (urlparse(str(url)).hostname or "").lower()
    except ValueError:
        return ""


def norm_host(entry: Any) -> str:
    """``https://x.com``, ``x.com:443``, ``*.x.com`` → ``x.com``."""
    s = str(entry or "").strip().lower()
    if "://" in s:
        s = host_of(s)
    s = s.split("/", 1)[0].split(":", 1)[0]
    s = s.removeprefix("*.")
    return s.strip(".")


def host_matches(host: str, patterns: Any) -> bool:
    host = (host or "").lower()
    for p in patterns or ():
        p = norm_host(p)
        if p and (host == p or host.endswith("." + p)):
            return True
    return False


class Refusal(Exception):
    """Answer the command with ``status`` / ``code`` instead of a result."""

    def __init__(self, status: str, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def _deny(message: str, code: str = "user_denied") -> Refusal:
    return Refusal("denied", code, message)


def _error(code: str, message: str) -> Refusal:
    return Refusal("error", code, message)


@dataclass
class PawnTab:
    url: str = ""
    origins: list[str] = field(default_factory=list)
    read_only: bool = True
    snapshot: str = ""  # last outline seen (password-field detection)

    @property
    def host(self) -> str:
        return host_of(self.url)


class BrowseCommand(Command):
    name = "browse"
    title = "Lend my browser to Pawn"
    description = (
        "Lets Pawn read and act in Pawn's own tabs of this desktop's browser (OpenCode Browse). "
        "Actions and recipes ask you first on the HUD."
    )
    default_enabled = False
    order = 91

    def __init__(self) -> None:
        super().__init__()
        self.bridge: Optional[BrowseBridge] = None
        self.tabs: dict[str, PawnTab] = {}
        self.session_sites: set[str] = set()  # "Allow on this site until restart"
        self.wall: Callable[[], float] = time.time
        self.mono: Callable[[], float] = time.monotonic
        self._lock = threading.Lock()  # one browse command at a time
        self._tabs_lock = threading.Lock()
        self._asks: dict[str, tuple[threading.Event, list[str]]] = {}
        self._ask_seq = 0
        self._conn: tuple[float, bool] = (-1e9, False)

    # ------------------------------------------------------------------ config

    def _cfg_list(self, key: str) -> list[str]:
        raw = self.config.get(key) or []
        if isinstance(raw, str):
            raw = [raw]
        return [norm_host(x) for x in raw if norm_host(x)]

    @property
    def trusted_hosts(self) -> list[str]:
        return self._cfg_list("trusted_hosts")

    @property
    def deny_hosts(self) -> list[str]:
        return self._cfg_list("deny_hosts")

    @property
    def allow_hosts(self) -> list[str]:
        return self._cfg_list("allow_hosts")

    @property
    def confirm_timeout_s(self) -> float:
        return float(self.config.get("confirm_timeout_s") or 25.0)

    @property
    def recipe_confirm_timeout_s(self) -> float:
        return float(self.config.get("recipe_confirm_timeout_s") or 45.0)

    @property
    def call_timeout_ms(self) -> int:
        return int(self.config.get("timeout_ms") or 20000)

    @property
    def handoff_s(self) -> float:
        return float(self.config.get("handoff_s") or 0.0)

    @property
    def approved_path(self) -> Path:
        raw = self.config.get("approved_recipes")
        return Path(os.path.expanduser(str(raw))) if raw else config_dir() / "approved-recipes.json"

    def setup(self, ctx: CommandContext) -> None:
        if self.bridge is None:
            self.bridge = BrowseBridge(str(self.config.get("binary") or ""))

    # ------------------------------------------------------------------ availability

    def connected(self, max_age_s: float = 50.0) -> bool:
        """``browse status --json`` says connected (cached ``max_age_s``)."""
        checked, value = self._conn
        if self.mono() - checked < max_age_s:
            return value
        value = bool(self.bridge and self.bridge.connected())
        self._conn = (self.mono(), value)
        return value

    def available(self) -> bool:
        reg = self.ctx.registry if self.ctx else None
        if reg is None or not reg.is_enabled(self.name):
            return False
        return self.connected()

    # ------------------------------------------------------------------ entry point

    def handle(
        self,
        tool: str,
        args: dict[str, Any],
        fetch_recipe: Optional[Callable[[str], dict[str, Any]]] = None,
    ) -> tuple[str, dict[str, Any], str]:
        op = str(args.get("op") or ("run" if tool == "browse_run" else ""))
        with self._lock:
            try:
                if self.bridge is None:
                    raise _error("browse_not_running", "Browse is not set up on this desktop")
                if tool == "browse_read":
                    result = self.read(op, args)
                elif tool == "browse_act":
                    result = self.act(op, args)
                elif tool == "browse_run":
                    result = self.run_recipe(args, fetch_recipe)
                else:
                    raise _error("unsupported", f"unsupported tool {tool}")
            except Refusal as exc:
                return exc.status, {"op": op, "code": exc.code}, str(exc)[:500]
            except BrowseError as exc:
                return "error", {"op": op, "code": exc.code}, str(exc)[:500]
        return "ok", result, ""

    # ------------------------------------------------------------------ browse_read

    def read(self, op: str, args: dict[str, Any]) -> dict[str, Any]:
        max_chars = self._max_chars(args)
        if op == "open":
            url, origins = self._open_args(args)
            nav, tab = self._navigate(
                {"url": url, "readOnly": True, "allowedOrigins": origins, "group": GROUP, "waitUntil": "load"},
                origins,
                read_only=True,
            )
            result: dict[str, Any] = {"op": "open", "tab": tab, "url": nav.get("url") or url}
            for key in ("title", "status"):
                if nav.get(key) is not None:
                    result[key] = nav[key]
            self._copy_flags(nav, result)
            self._maybe_handoff(tab, nav)
            if args.get("text", True) is not False:
                result.update(self._page_text(tab, max_chars))
            return result
        tab = self._own_tab(args)
        if op == "text":
            return {"op": "text", "tab": tab, **self._page_text(tab, max_chars)}
        if op == "snapshot":
            return {"op": "snapshot", "tab": tab, **self._snapshot(tab, max_chars, interactive=False)}
        if op == "close":
            self._close(tab)
            return {"op": "close", "tab": tab}
        raise _error("bad_args", f"unknown browse_read op {op!r}")

    # ------------------------------------------------------------------ browse_act

    def act(self, op: str, args: dict[str, Any]) -> dict[str, Any]:
        after = str(args.get("after") or "snapshot")
        if after not in ("snapshot", "text", "none"):
            raise _error("bad_args", f"after must be snapshot, text or none (got {after!r})")
        max_chars = self._max_chars(args)
        ms = self._timeout_ms(args)
        if op == "open":
            url, origins = self._open_args(args)
            nav, tab = self._navigate(
                {
                    "url": url,
                    "readOnly": False,
                    "allowedOrigins": origins,
                    "group": GROUP,
                    "waitUntil": "load",
                    "timeout": ms,
                },
                origins,
                read_only=False,
            )
            result: dict[str, Any] = {"op": "open", "tab": tab, "url": nav.get("url") or url}
            if nav.get("title") is not None:
                result["title"] = nav["title"]
            self._copy_flags(nav, result)
            self._maybe_handoff(tab, nav)
            return self._after(result, tab, after, max_chars)

        tab = self._own_tab(args)
        info = self.tabs[tab]
        target = self._target(args)
        if op in CONFIRM_OPS:
            self._confirm_action(tab, op, args)
        if op == "click":
            if not target:
                raise _error("bad_args", "click needs ref or selector")
            tool, call = "click", {"tab": tab, **target}
        elif op == "fill":
            if not target:
                raise _error("bad_args", "fill needs ref or selector")
            tool, call = "fill", {"tab": tab, **target, "value": str(args.get("value") or ""), "submit": bool(args.get("submit"))}
        elif op == "type":
            tool, call = "type", {"tab": tab, "text": str(args.get("text") or ""), **target, "submit": bool(args.get("submit"))}
        elif op == "press":
            key = str(args.get("key") or "")
            if not key:
                raise _error("bad_args", "press needs key")
            tool, call = "press", {"tab": tab, "key": key, **target}
        elif op == "select":
            if not target:
                raise _error("bad_args", "select needs ref or selector")
            tool, call = "select", {"tab": tab, **target, "values": args.get("value")}
        elif op == "scroll":
            to = str(args.get("to") or "down")
            if to in ("down", "up"):
                call = {"tab": tab, "deltaY": 800 if to == "down" else -800}
            elif to in ("top", "bottom"):
                call = {"tab": tab, "to": to}
            else:
                raise _error("bad_args", f"scroll to must be up, down, top or bottom (got {to!r})")
            tool = "scroll"
        elif op == "goto":
            url = str(args.get("url") or "")
            if not url.startswith(("http://", "https://")):
                raise _error("bad_args", "goto needs an http(s) url")
            host = host_of(url)
            if not host_matches(host, info.origins):
                raise _deny(f"{host} is outside this tab's allowed origins")
            self._check_host_lists([host])
            tool, call = "navigate", {"tab": tab, "url": url, "waitUntil": "load"}
        elif op == "back":
            tool, call = "navigate", {"tab": tab, "action": "back"}
        elif op == "wait":
            call = {"tab": tab}
            if args.get("text"):
                call["text"] = str(args["text"])
            elif args.get("ms"):
                call["ms"] = int(args["ms"])
            wait_ms = int(args.get("ms") or ms)
            tool = "wait_for"
            call["timeout"] = wait_ms
        else:
            raise _error("bad_args", f"unknown browse_act op {op!r}")
        call.setdefault("timeout", ms)
        out = self._call(tool, call, tab=tab, timeout_ms=int(call["timeout"]))
        done = out.value
        result = {"op": op, "tab": tab, "done": self._shrink(done)}
        if isinstance(done, dict):
            if done.get("url"):
                result["url"] = done["url"]
                info.url = str(done["url"])
            if done.get("title") is not None:
                result["title"] = done["title"]
            new_tabs = done.get("new_tabs") or done.get("newTabs")
            if new_tabs:
                result["new_tabs"] = new_tabs
                for t in new_tabs if isinstance(new_tabs, list) else [new_tabs]:
                    tid = str(t.get("tab") or t.get("id") or "") if isinstance(t, dict) else str(t)
                    if tid:
                        self._own(tid, PawnTab(url="", origins=list(info.origins), read_only=info.read_only))
            self._copy_flags(done, result)
        return self._after(result, tab, after, max_chars)

    def _after(self, result: dict[str, Any], tab: str, after: str, max_chars: int) -> dict[str, Any]:
        if after == "snapshot":
            result.update(self._snapshot(tab, max_chars, interactive=True))
        elif after == "text":
            page = self._page_text(tab, max_chars)
            for key in ("url", "title"):
                if key in page:
                    result[key] = page.pop(key)
            result.update(page)
        return result

    # ------------------------------------------------------------------ browse_run

    def run_recipe(self, args: dict[str, Any], fetch: Optional[Callable[[str], dict[str, Any]]]) -> dict[str, Any]:
        slug = str(args.get("recipe") or "").strip()
        expected = str(args.get("sha256") or "").strip().lower()
        dry_run = bool(args.get("dry_run"))
        if not slug or not expected:
            raise _error("bad_args", "recipe and sha256 are required")
        if fetch is None:
            raise _error("unsupported", "no recipe endpoint on this device")
        try:
            recipe = fetch(slug)
        except Exception as exc:
            raise _error("bad_recipe", f"could not fetch recipe {slug}: {exc}") from exc
        if not isinstance(recipe, dict):
            raise _error("bad_recipe", "recipe is not an object")
        script = recipe.get("script")
        start_url = recipe.get("start_url")
        origins = recipe.get("origins") or []
        read_only = recipe.get("read_only", True)
        if not isinstance(script, str) or not script.strip():
            raise _error("bad_recipe", "recipe has no script")
        if not isinstance(start_url, str) or not start_url.startswith(("http://", "https://")):
            raise _error("bad_recipe", "recipe has no http(s) start_url")
        if not isinstance(origins, list) or not all(isinstance(o, str) for o in origins):
            raise _error("bad_recipe", "recipe origins must be a list of strings")
        # Never trust the server's own sha256 field: recompute.
        digest = recipe_hash(script, start_url, origins, read_only)
        if digest != expected:
            raise _error("recipe_changed", f"recipe {slug} changed (hash {digest[:12]}… ≠ {expected[:12]}…)")
        bad = forbidden_names(script)
        if bad:
            raise _error("bad_recipe", f"recipe script uses forbidden names: {', '.join(bad)}")
        start_host = host_of(start_url)
        allowed = [start_host] + [o for o in origins if norm_host(o) != start_host]
        self._check_host_lists([start_host, *origins])
        self._approve_recipe(digest, recipe, slug, dry_run)

        timeout_s = max(5.0, min(float(args.get("timeout_s") or 60), 70.0))
        nav, tab = self._navigate(
            {"url": start_url, "readOnly": bool(read_only), "allowedOrigins": allowed, "group": GROUP, "waitUntil": "load"},
            allowed,
            read_only=bool(read_only),
        )
        try:
            out = self._call(
                "execute",
                {"code": script, "tab": tab, "timeoutMs": int(timeout_s * 1000)},
                tab=tab,
                timeout_ms=int(timeout_s * 1000),
            )
        finally:
            try:
                self._close(tab)
            except BrowseError as exc:
                logger.info("browse: could not close recipe tab %s: %s", tab, exc)
        result: dict[str, Any] = {
            "op": "run",
            "recipe": slug,
            "sha256": digest,
            "dry_run": dry_run,
            "url": nav.get("url") or start_url,
        }
        if nav.get("title") is not None:
            result["title"] = nav["title"]
        result["output"] = out.value
        return result

    def approved(self) -> dict[str, Any]:
        try:
            data = json.loads(self.approved_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError):
            logger.warning("browse: unreadable %s — no recipe approved", self.approved_path)
            return {}
        return data if isinstance(data, dict) else {}

    def approve(self, digest: str, recipe: dict[str, Any], slug: str) -> None:
        data = self.approved()
        data[digest] = {
            "slug": slug,
            "name": recipe.get("name") or slug,
            "start_url": recipe.get("start_url"),
            "origins": list(recipe.get("origins") or []),
            "read_only": bool(recipe.get("read_only", True)),
            "approved_at": int(self.wall()),
        }
        path = self.approved_path
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        tmp.replace(path)

    def _approve_recipe(self, digest: str, recipe: dict[str, Any], slug: str, dry_run: bool) -> None:
        if digest in self.approved():
            return
        read_only = bool(recipe.get("read_only", True))
        steps = recipe.get("steps") or []
        if not isinstance(steps, list):
            steps = [str(steps)]
        answer = self.ask(
            {
                "question": "Pawn wants to run a recipe in your browser" + (" (dry run)" if dry_run else ""),
                "rows": {
                    "recipe": str(recipe.get("name") or slug),
                    "start": str(recipe.get("start_url") or ""),
                    "origins": ", ".join(str(o) for o in recipe.get("origins") or []) or "—",
                    "mode": "read-only" if read_only else "CAN CHANGE THINGS (not read-only)",
                },
                "steps": [str(s)[:200] for s in steps[:20]],
                "warn": not read_only,
                "buttons": [
                    {"action": "allow", "label": "Approve"},
                    {"action": "allow_once", "label": "Run once"},
                    {"action": "deny", "label": "Deny", "kind": "deny"},
                ],
            },
            self.recipe_confirm_timeout_s,
        )
        if answer == "allow":
            self.approve(digest, recipe, slug)
            return
        if answer == "allow_once":
            return
        if answer is None:
            raise _deny(f"recipe {slug} is not approved on this device", "not_approved")
        raise _deny(f"the user refused recipe {slug}")

    # ------------------------------------------------------------------ safety

    def _open_args(self, args: dict[str, Any]) -> tuple[str, list[str]]:
        url = str(args.get("url") or "").strip()
        if not url.startswith(("http://", "https://")) or not host_of(url):
            raise _error("bad_args", "open needs an http(s) url")
        origins = args.get("allowed_origins")
        if not isinstance(origins, list) or not origins or not all(isinstance(o, str) and o.strip() for o in origins):
            raise _error("bad_args", "allowed_origins must be a non-empty list")
        origins = [o.strip() for o in origins]
        if not host_matches(host_of(url), origins):
            raise _error("bad_args", f"{host_of(url)} is not in allowed_origins")
        self._check_host_lists([host_of(url), *origins])
        return url, origins

    def _check_host_lists(self, hosts: list[str]) -> None:
        deny = self.deny_hosts
        allow = self.allow_hosts
        for h in hosts:
            host = norm_host(h)
            if deny and host_matches(host, deny):
                raise _deny(f"{host} is on this desktop's deny list")
            if allow and not host_matches(host, allow):
                raise _deny(f"{host} is not on this desktop's allow list")

    def _own_tab(self, args: dict[str, Any]) -> str:
        tab = str(args.get("tab") or "").strip()
        if not tab:
            raise _error("bad_args", "tab is required")
        with self._tabs_lock:
            if tab not in self.tabs:
                raise _deny(f"tab {tab} was not opened for Pawn")
        return tab

    def _own(self, tab: str, info: PawnTab) -> None:
        with self._tabs_lock:
            self.tabs[tab] = info

    def _forget(self, tab: str) -> None:
        with self._tabs_lock:
            self.tabs.pop(tab, None)

    @staticmethod
    def _target(args: dict[str, Any]) -> dict[str, str]:
        if args.get("ref"):
            return {"ref": str(args["ref"])}
        if args.get("selector"):
            return {"selector": str(args["selector"])}
        return {}

    def _target_line(self, tab: str, args: dict[str, Any]) -> Optional[str]:
        ref = args.get("ref")
        if not ref:
            return None
        marker = f"[ref={ref}]"
        for line in self.tabs[tab].snapshot.splitlines():
            if marker in line:
                return line.strip().lstrip("- ").strip()
        return None

    def password_target(self, tab: str, op: str, args: dict[str, Any]) -> Optional[bool]:
        """True = a password field, False = clearly not, None = can't tell."""
        if op not in ("fill", "type"):
            return False
        selector = str(args.get("selector") or "")
        if selector:
            return True if _PASSWORD.search(selector) else None
        line = self._target_line(tab, args)
        if line is None:
            return None
        return bool(_PASSWORD.search(line))

    def _confirm_action(self, tab: str, op: str, args: dict[str, Any]) -> None:
        info = self.tabs[tab]
        host = info.host or "?"
        pw = self.password_target(tab, op, args)
        if pw:
            raise _deny("Pawn never types into password fields")
        trusted = host_matches(host, self.trusted_hosts) or host in self.session_sites
        if trusted and pw is False:
            return
        target = self._target_line(tab, args) or args.get("selector") or args.get("ref") or "the focused element"
        rows = {"site": host, "action": op, "target": str(target)[:160]}
        if op == "fill":
            rows["value"] = str(args.get("value") or "")[:120]
        elif op == "type":
            rows["text"] = str(args.get("text") or "")[:120]
        elif op == "press":
            rows["key"] = str(args.get("key") or "")
        elif op == "select":
            rows["value"] = str(args.get("value") or "")[:120]
        if op in ("fill", "type") and args.get("submit"):
            rows["then"] = "submit"
        buttons = [{"action": "allow", "label": "Allow"}]
        if pw is False:
            buttons.append({"action": "allow_site", "label": "Allow on this site"})
        buttons.append({"action": "deny", "label": "Deny", "kind": "deny"})
        answer = self.ask(
            {"question": f"Pawn wants to {op} on {host}", "rows": rows, "warn": pw is None and op in ("fill", "type"), "buttons": buttons},
            self.confirm_timeout_s,
        )
        if answer == "allow_site":
            self.session_sites.add(host)
            return
        if answer == "allow":
            return
        raise _deny("the user did not allow this action" if answer else "no answer on the desktop (timed out)")

    # ------------------------------------------------------------------ HUD prompts

    def ask(self, data: dict[str, Any], timeout_s: float) -> Optional[str]:
        """Open a confirm window; the clicked button's action, or None on timeout."""
        ctx = self.ctx
        if ctx is None:
            return None
        with self._tabs_lock:
            self._ask_seq += 1
            wid = self.widget_id(f"ask-{self._ask_seq}")
            event = threading.Event()
            box: list[str] = []
            self._asks[wid] = (event, box)
        payload = dict(data)
        payload["expires_at"] = int((self.wall() + timeout_s) * 1000)
        ctx.ui.open(wid, "confirm", command=self.name, title="PAWN · BROWSER", anchor="center", data=payload)
        try:
            event.wait(timeout_s)
        finally:
            with self._tabs_lock:
                self._asks.pop(wid, None)
            ctx.ui.close(wid)
        return box[0] if box else None

    def on_ui_action(self, widget_id: str, action: str, data: dict[str, Any]) -> None:
        with self._tabs_lock:
            pending = self._asks.get(widget_id)
        if pending is None:
            if self.ctx is not None and widget_id.startswith(self.widget_id("notice")):
                self.ctx.ui.close(widget_id)
            return
        event, box = pending
        if not box:
            box.append(action)
        event.set()

    def _notice(self, tab: str, text: str) -> None:
        if self.ctx is None:
            return
        self.ctx.ui.open(
            self.widget_id(f"notice-{tab}"),
            "text",
            command=self.name,
            title="PAWN NEEDS YOU",
            anchor="tr",
            data={"text": text},
        )

    # ------------------------------------------------------------------ Browse calls

    def _timeout_ms(self, args: dict[str, Any]) -> int:
        try:
            ms = int(args.get("timeout_ms") or self.call_timeout_ms)
        except (TypeError, ValueError):
            ms = self.call_timeout_ms
        return max(1000, min(ms, 35000))

    @staticmethod
    def _max_chars(args: dict[str, Any]) -> int:
        try:
            return max(100, min(int(args.get("max_chars") or DEFAULT_MAX_CHARS), 150000))
        except (TypeError, ValueError):
            return DEFAULT_MAX_CHARS

    def _call(self, tool: str, call: dict[str, Any], *, tab: Optional[str] = None, timeout_ms: Optional[int] = None):
        timeout_s = (timeout_ms or self.call_timeout_ms) / 1000.0 + 5.0
        try:
            return self.bridge.call(tool, call, timeout_s=timeout_s)  # type: ignore[union-attr]
        except BrowseError as exc:
            if tab and _TAB_GONE.search(str(exc)):
                self._forget(tab)
            raise

    def _navigate(self, call: dict[str, Any], origins: list[str], *, read_only: bool) -> tuple[dict[str, Any], str]:
        call.setdefault("timeout", self.call_timeout_ms)
        try:
            out = self._call("navigate", call, timeout_ms=int(call["timeout"]))
        except BrowseError as exc:
            m = _OPENED_TAB.search(str(exc))
            if m:
                try:
                    self.bridge.call("tabs", {"action": "close", "tab": m.group(1)}, timeout_s=10.0)  # type: ignore[union-attr]
                except BrowseError:
                    logger.info("browse: could not close failed tab %s", m.group(1))
            raise
        nav = out.value if isinstance(out.value, dict) else {}
        tab = str(nav.get("tab") or nav.get("tabId") or nav.get("id") or out.tab or "")
        if not tab:
            raise BrowseError("navigate returned no tab id")
        self._own(tab, PawnTab(url=str(nav.get("url") or call.get("url") or ""), origins=list(origins), read_only=read_only))
        return nav, tab

    def _close(self, tab: str) -> None:
        try:
            self._call("tabs", {"action": "close", "tab": tab}, tab=tab, timeout_ms=10000)
        finally:
            self._forget(tab)

    def _page_text(self, tab: str, max_chars: int) -> dict[str, Any]:
        out = self._call("execute", {"tab": tab, "code": PAGE_TEXT, "timeoutMs": self.call_timeout_ms}, tab=tab)
        value = out.value
        if isinstance(value, dict) and "text" not in value and isinstance(value.get("result"), dict):
            value = value["result"]
        if not isinstance(value, dict):
            value = {"text": str(value or "")}
        page: dict[str, Any] = {}
        if value.get("title") is not None:
            page["title"] = value["title"]
        if value.get("url"):
            page["url"] = value["url"]
            if tab in self.tabs:
                self.tabs[tab].url = str(value["url"])
        page.update(clip(clean_text(str(value.get("text") or "")), max_chars))
        links = clean_links(value.get("links"))
        if links:
            page["links"] = links
        return page

    def _snapshot(self, tab: str, max_chars: int, *, interactive: bool) -> dict[str, Any]:
        call: dict[str, Any] = {"tab": tab}
        if interactive:
            call["interactive"] = True
        out = self._call("snapshot", call, tab=tab)
        value = out.value
        if isinstance(value, dict):
            value = value.get("snapshot") or value.get("text") or value.get("outline") or json.dumps(value)
        text = str(value or "").strip()
        if tab in self.tabs:
            self.tabs[tab].snapshot = text
        return {"outline": True, **clip(text, max_chars)}

    @staticmethod
    def _shrink(value: Any) -> Any:
        dumped = json.dumps(value, ensure_ascii=False, default=str)
        return value if len(dumped) <= DONE_MAX_CHARS else dumped[:DONE_MAX_CHARS]

    @staticmethod
    def _copy_flags(src: dict[str, Any], dst: dict[str, Any]) -> None:
        for key in ("challenge", "warning", "pending", "dialog"):
            if src.get(key):
                dst[key] = src[key]

    def _maybe_handoff(self, tab: str, nav: dict[str, Any]) -> None:
        if not nav.get("challenge"):
            return
        host = host_of(str(nav.get("url") or "")) or "a site"
        self._notice(tab, f"Pawn needs you in its tab on {host} (captcha/login).")
        if self.handoff_s <= 0:
            return
        timeout_ms = int(min(self.handoff_s, 30.0) * 1000)
        try:
            self._call(
                "handoff",
                {"tab": tab, "message": "Pawn needs you here: solve the check, then press Continue.", "timeoutMs": timeout_ms},
                tab=tab,
                timeout_ms=timeout_ms,
            )
        except BrowseError as exc:
            raise _error("needs_human", f"nobody solved the check on {host}: {exc}") from exc
        finally:
            if self.ctx is not None:
                self.ctx.ui.close(self.widget_id(f"notice-{tab}"))

    # ------------------------------------------------------------------ lifecycle

    def cancel_prompts(self) -> None:
        with self._tabs_lock:
            pending = list(self._asks.values())
        for event, box in pending:
            if not box:
                box.append("deny")
            event.set()

    def close_all(self) -> None:
        for tab in list(self.tabs):
            try:
                self._close(tab)
            except BrowseError:
                pass

    def on_disable(self) -> None:
        self.cancel_prompts()
        if self.tabs and self.bridge is not None:
            threading.Thread(target=self.close_all, name="pawn-browse-close", daemon=True).start()
        self._conn = (-1e9, False)

    def shutdown(self) -> None:
        self.cancel_prompts()
