"""Lend my browser to Pawn: Browse bridge, browse_* device tools, safety rules.

Built on ``tests/contracts/browse`` (copies of pawnai ``contracts/browse``).
A fake ``browse`` CLI records every call, so each contract ``args`` is checked
against the Browse call it must turn into.
"""

from __future__ import annotations

import json
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import pytest

from pawn_assistant.browse_bridge import (
    FORBIDDEN_IN_SCRIPT,
    PAGE_TEXT,
    BrowseBridge,
    BrowseError,
    MAX_LINKS,
    clean_links,
    clean_text,
    error_message,
    forbidden_names,
    parse_output,
    recipe_hash,
    tab_value,
)
from pawn_assistant.commands import CommandContext, CommandRouter
from pawn_assistant.commands.builtin.browse import BrowseCommand
from pawn_assistant.commands.builtin.device import DeviceCommand
from pawn_assistant.commands.registry import CommandRegistry
from pawn_assistant.server_api import (
    BROWSE_CAPABILITIES,
    DESKTOP_CAPABILITIES,
    DeviceIdentity,
    ServerError,
)

CONTRACT = Path(__file__).parent / "contracts" / "browse"
CASES = json.loads((CONTRACT / "cases.json").read_text(encoding="utf-8"))
HASH = json.loads((CONTRACT / "hash.json").read_text(encoding="utf-8"))
VECTOR = HASH["vector"]

READ_TAB = "474331441"
BROWSE_STRING_TAB_ERROR = (
    "browse: tab ids you choose are lowercase slugs like `work-mail` (letters, digits and dashes, "
    'starting with a letter), not "{tab}"'
)
ACT_TAB = "2056134798"
OUTLINE = "\n".join(
    [
        '- searchbox "Search Wikipedia" [ref=e1]',
        '- button "Search" [ref=e2]',
        '- textbox "Search products" [ref=e3]',
        '- textbox "Password" [ref=e5]',
        '- combobox "Sort by" [ref=e7]',
        '- link "Next page" [ref=e9]',
    ]
)


# ------------------------------------------------------------------ fakes


class FakeBrowse:
    """Stands in for the ``browse`` CLI: ``runner(argv, timeout)``."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.connected = True
        self.fail: dict[str, tuple[int, str, str]] = {}  # tool → (rc, stdout, stderr)
        self.page = {"title": "Example Domain", "url": "https://example.com/", "text": "Example Domain  \r\n\n\n\n\nThis domain is for use in documentation examples."}
        self.script_output: Any = [{"id": "50736464", "title": "Post Quantum WireGuard", "points": "286 points"}]

    def tools(self) -> list[str]:
        return [t for t, _ in self.calls]

    def last(self, tool: str) -> dict[str, Any]:
        return [a for t, a in self.calls if t == tool][-1]

    def __call__(self, argv: list[str], timeout_s: float) -> subprocess.CompletedProcess:
        tool = argv[1]
        if tool == "status":
            out = json.dumps({"connected": self.connected})
            return subprocess.CompletedProcess(argv, 0, out, "")
        assert argv[2] == "--json", argv
        args = json.loads(argv[3])
        self.calls.append((tool, args))
        tab = args.get("tab")
        if isinstance(tab, str) and tab.isdigit():
            return subprocess.CompletedProcess(argv, 1, "", BROWSE_STRING_TAB_ERROR.format(tab=tab))
        if tool in self.fail:
            rc, out, err = self.fail[tool]
            return subprocess.CompletedProcess(argv, rc, out, err)
        return subprocess.CompletedProcess(argv, 0, self.respond(tool, args), "")

    def respond(self, tool: str, args: dict[str, Any]) -> str:
        if tool == "navigate":
            if "tab" in args:
                return json.dumps({"ok": True, "url": args.get("url", "https://en.wikipedia.org/wiki/Main_Page")})
            url = args["url"]
            if "wikipedia" in url:
                return f"tab: {ACT_TAB}\n" + json.dumps({"tab": int(ACT_TAB), "url": url, "title": "Wikipedia, the free encyclopedia"}) + "\nPage: 1 navigation\n"
            if "ycombinator" in url:
                return json.dumps({"tab": 777, "url": url, "title": "Hacker News", "status": 200})
            return f"tab: {READ_TAB}\n" + json.dumps({"tab": int(READ_TAB), "url": "https://example.com/", "title": "Example Domain", "status": 200}) + "\nPage: 1 navigation\n"
        if tool == "execute":
            if args["code"] == PAGE_TEXT:
                return f"tab: {args['tab']}\n" + json.dumps(self.page) + "\n"
            return json.dumps(self.script_output) + "\nPage: 0 navigations\n"
        if tool == "snapshot":
            if args.get("interactive"):
                return OUTLINE + "\n"
            return '- heading "Example Domain" [level=1]\n- link "Learn more" [ref=e1]\n'
        if tool == "fill":
            return json.dumps({"submitted": True, "navigated": True})
        if tool == "tabs":
            return json.dumps({"closed": args["tab"]})
        return json.dumps({"ok": True})


class FakeDeviceClient:
    def __init__(self) -> None:
        self.results: list[tuple[str, str, dict, str]] = []
        self.updates: list[dict] = []
        self.recipes: dict[str, Any] = {}
        self.ident = DeviceIdentity("http://x", "dev1", "tok", "laptop")

    def post_result(self, cid, status, result=None, message=""):
        self.results.append((cid, status, result or {}, message))
        return True

    def presence(self, state, **flags):
        return {}

    def pending(self):
        return []

    def update(self, **fields):
        self.updates.append(fields)
        return {}

    def recipe(self, slug):
        if slug not in self.recipes:
            raise ServerError("HTTP 404: no such recipe", 404)
        return dict(self.recipes[slug])


class Rig:
    def __init__(self, tmp_path: Path, browse_cfg: Optional[dict] = None) -> None:
        self.ctx = CommandContext()
        cfg = {"approved_recipes": str(tmp_path / "approved-recipes.json"), **(browse_cfg or {})}
        self.reg = CommandRegistry(
            config={"device": {"start_threads": False}, "browse": cfg},
            entry_points=False,
            state_path=tmp_path / "commands.json",
        )
        CommandRouter(ctx=self.ctx, registry=self.reg)
        self.dev = self.reg.get("device")
        self.browse = self.reg.get("browse")
        assert isinstance(self.dev, DeviceCommand) and isinstance(self.browse, BrowseCommand)
        self.dev.client = FakeDeviceClient()
        self.dev.spawn = lambda fn: fn()
        self.cli = FakeBrowse()
        self.browse.bridge = BrowseBridge("browse", runner=self.cli)
        self.asks: list[dict[str, Any]] = []
        self.answer: Optional[str] = "allow"
        self.browse.ask = self._ask  # type: ignore[method-assign]
        self.seq = 0

    def _ask(self, data: dict[str, Any], timeout_s: float) -> Optional[str]:
        self.asks.append(data)
        return self.answer

    def lend(self, on: bool = True) -> None:
        assert self.reg.set_enabled("browse", on)

    def send(self, tool: str, args: dict[str, Any]) -> tuple[str, dict, str]:
        self.seq += 1
        expires = (datetime.now(timezone.utc) + timedelta(seconds=60)).replace(tzinfo=None).isoformat()
        self.dev.dispatch({"id": f"c{self.seq}", "tool": tool, "args": json.loads(json.dumps(args)), "expires_at": expires})
        _cid, status, result, message = self.dev.client.results[-1]
        return status, result, message


@pytest.fixture
def rig(tmp_path: Path):
    r = Rig(tmp_path)
    r.lend()
    yield r
    r.reg.shutdown()


def _open_read(rig: Rig) -> str:
    status, result, _ = rig.send("browse_read", {"op": "open", "url": "https://example.com", "allowed_origins": ["example.com"]})
    assert status == "ok"
    return result["tab"]


def _open_act(rig: Rig) -> str:
    status, result, _ = rig.send(
        "browse_act", {"op": "open", "url": "https://en.wikipedia.org/wiki/Main_Page", "allowed_origins": ["en.wikipedia.org"]}
    )
    assert status == "ok"
    return result["tab"]


# ------------------------------------------------------------------ bridge


def test_parse_output_tab_line_json_and_summary() -> None:
    out = parse_output('tab: 42\n{"a": [1, 2], "b": "x"}\nPage: 1 navigation\n')
    assert out.value == {"a": [1, 2], "b": "x"} and out.tab == "42"
    out = parse_output('[{"id": 1}]\nPage: 0 navigations')
    assert out.value == [{"id": 1}] and out.tab is None
    out = parse_output('- heading "Example" [level=1]\n- link "More" [ref=e1]\n')
    assert out.value == '- heading "Example" [level=1]\n- link "More" [ref=e1]'


def test_error_message_and_codes() -> None:
    assert error_message("", "warn\nbrowse: extension not connected\n") == "extension not connected"
    assert error_message("browse: boom", "") == "boom"

    def runner(argv, timeout_s):
        return subprocess.CompletedProcess(argv, 1, "", "browse: relay not connected")

    with pytest.raises(BrowseError) as exc:
        BrowseBridge("browse", runner=runner).call("navigate", {"url": "https://x"})
    assert exc.value.code == "browse_not_running"

    def slow(argv, timeout_s):
        raise subprocess.TimeoutExpired(argv, timeout_s)

    with pytest.raises(BrowseError) as exc:
        BrowseBridge("browse", runner=slow).call("snapshot", {"tab": "1"})
    assert exc.value.code == "timeout"
    assert BrowseBridge("browse", runner=runner).connected() is False


class RelayCli:
    """Browse 0.1.x: the relay starts on the first tool call; ``status`` alone does not start it."""

    RELAY_DOWN = {"relay": {"running": False, "endpoint": "http://127.0.0.1:19988"}, "setup": {"installed": True}}

    def __init__(self, reconnect_polls: int = 2) -> None:
        self.running = False
        self.reconnect_polls = reconnect_polls  # status polls before the extension is back
        self.tools: list[str] = []

    def __call__(self, argv, timeout_s):
        tool = argv[1]
        if tool == "status":
            if not self.running:
                return subprocess.CompletedProcess(argv, 0, json.dumps(self.RELAY_DOWN), "")
            ok = self.reconnect_polls <= 0
            self.reconnect_polls -= 1
            return subprocess.CompletedProcess(argv, 0, json.dumps({"connected": ok, "relay": {"pid": 1}}), "")
        self.tools.append(tool)
        self.running = True
        return subprocess.CompletedProcess(argv, 0, '{"tabs":[]}', "")


def _clocked(bridge: BrowseBridge) -> list[float]:
    t = [0.0]
    bridge.mono = lambda: t[0]

    def sleep(s: float) -> None:
        t[0] += s

    bridge.sleep = sleep
    return t


def test_connected_wakes_stopped_relay() -> None:
    cli = RelayCli(reconnect_polls=3)
    bridge = BrowseBridge("browse", runner=cli)
    _clocked(bridge)
    assert bridge.connected() is True
    assert cli.tools == ["tabs"]  # one read-only wake call
    assert BrowseBridge("browse", runner=cli).connected() is True and cli.tools == ["tabs"]  # relay up: no wake


def test_connected_gives_up_when_browser_stays_offline() -> None:
    cli = RelayCli(reconnect_polls=10**6)
    bridge = BrowseBridge("browse", runner=cli)
    t = _clocked(bridge)
    assert bridge.connected(wait_s=5.0) is False
    assert cli.tools == ["tabs"] and 5.0 <= t[0] <= 6.0


def test_bridge_passes_args_as_json() -> None:
    seen: list[list[str]] = []

    def runner(argv, timeout_s):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, "{}", "")

    BrowseBridge("/opt/browse", runner=runner).call("execute", {"tab": "1", "code": "line1\nline2"})
    assert seen[0][:3] == ["/opt/browse", "execute", "--json"]
    assert json.loads(seen[0][3]) == {"tab": 1, "code": "line1\nline2"}


def test_clean_text() -> None:
    assert clean_text("a b  \r\nc\n\n\n\n\nd  ") == "a b\nc\n\nd"


def test_hash_vector_and_forbidden_list() -> None:
    assert recipe_hash(VECTOR["script"], VECTOR["start_url"], VECTOR["origins"], VECTOR["read_only"]) == VECTOR["sha256"]
    assert recipe_hash("  " + VECTOR["script"] + "\n", VECTOR["start_url"], VECTOR["origins"], 1) == VECTOR["sha256"]
    assert list(FORBIDDEN_IN_SCRIPT) == HASH["forbidden_in_script"]
    assert forbidden_names("const p = await context.newPage();") == ["context.", "newPage"]
    assert forbidden_names(VECTOR["script"]) == []


# ------------------------------------------------------------------ contract cases

#: (tool, op) → Browse calls the device must make (tool names, in order).
EXPECTED_CALLS = {
    ("browse_read", "open"): ["navigate", "execute"],
    ("browse_read", "text"): ["execute"],
    ("browse_read", "snapshot"): ["snapshot"],
    ("browse_read", "close"): ["tabs"],
    ("browse_act", "open"): ["navigate", "snapshot"],
    ("browse_act", "fill"): ["fill", "execute"],
    ("browse_act", "click"): ["click", "snapshot"],
    ("browse_act", "type"): ["type", "snapshot"],
    ("browse_act", "press"): ["press", "snapshot"],
    ("browse_act", "select"): ["select", "snapshot"],
    ("browse_act", "scroll"): ["scroll", "snapshot"],
    ("browse_act", "goto"): ["navigate", "snapshot"],
    ("browse_act", "back"): ["navigate"],
    ("browse_act", "wait"): ["wait_for", "snapshot"],
}


def _expected_first_call(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    op = args["op"]
    tab = tab_value(args["tab"]) if "tab" in args else None
    ms = 20000
    if tool == "browse_read":
        return {
            "open": {"url": args.get("url"), "readOnly": True, "allowedOrigins": args.get("allowed_origins"), "group": "pawn", "waitUntil": "load", "timeout": ms},
            "text": {"tab": tab, "code": PAGE_TEXT, "timeoutMs": ms},
            "snapshot": {"tab": tab},
            "close": {"action": "close", "tab": tab},
        }[op]
    return {
        "open": {"url": args.get("url"), "readOnly": False, "allowedOrigins": args.get("allowed_origins"), "group": "pawn", "waitUntil": "load", "timeout": ms},
        "fill": {"tab": tab, "ref": args.get("ref"), "value": args.get("value"), "submit": True, "timeout": ms},
        "click": {"tab": tab, "ref": args.get("ref"), "timeout": ms},
        "type": {"tab": tab, "text": args.get("text"), "ref": args.get("ref"), "submit": True, "timeout": ms},
        "press": {"tab": tab, "key": args.get("key"), "timeout": ms},
        "select": {"tab": tab, "ref": args.get("ref"), "values": args.get("value"), "timeout": ms},
        "scroll": {"tab": tab, "deltaY": 800, "timeout": ms},
        "goto": {"tab": tab, "url": args.get("url"), "waitUntil": "load", "timeout": ms},
        "back": {"tab": tab, "action": "back", "timeout": ms},
        "wait": {"tab": tab, "text": args.get("text"), "timeout": args.get("ms")},
    }[op]


def test_contract_commands_map_to_browse_calls(rig: Rig) -> None:
    rig.cli.page = {"title": "Example Domain", "url": "https://example.com/", "text": "x" * 917}
    for case in CASES["commands"]:
        tool, args = case["tool"], case["args"]
        if tool == "browse_run":
            continue
        op = args["op"]
        if tool == "browse_act" and op == "fill":
            rig.cli.page = {"title": "Hacker News - Wikipedia", "url": "https://en.wikipedia.org/wiki/Hacker_News", "text": "y" * 13000}
        before = len(rig.cli.calls)
        status, result, message = rig.send(tool, args)
        assert status == "ok", (tool, op, result, message)
        made = rig.cli.calls[before:]
        assert [t for t, _ in made] == EXPECTED_CALLS[(tool, op)], (tool, op)
        assert made[0][1] == _expected_first_call(tool, args), (tool, op)
        if (tool, op) == ("browse_act", "open") or (tool == "browse_act" and made[-1][0] == "snapshot"):
            assert made[-1][1] == {"tab": tab_value(result["tab"]), "interactive": True}
        if (tool, op) == ("browse_read", "open"):
            assert made[1][1]["code"] == PAGE_TEXT and made[1][1]["tab"] == int(READ_TAB)
        if "result" in case:
            want = case["result"]
            # links: optional, only when the page has some (the canonical contract may list it).
            assert set(result) - {"links"} == set(want) - {"links"}, (tool, op, sorted(result), sorted(want))
            # chars/text in the contract are samples: check their consistency instead.
            for key in ("op", "tab", "url", "title", "status", "outline", "truncated", "done"):
                if key in want:
                    assert result[key] == want[key], (tool, op, key)
            if "text" in want:
                assert isinstance(result["text"], str) and len(result["text"]) <= int(args.get("max_chars") or 12000)
                assert result["chars"] == len(result["text"]) or result["truncated"]
        else:
            assert result["op"] == op and result["tab"] == args["tab"] and "done" in result


def test_read_open_cleans_and_clips(rig: Rig) -> None:
    status, result, _ = rig.send(
        "browse_read", {"op": "open", "url": "https://example.com", "allowed_origins": ["example.com"], "max_chars": 120}
    )
    assert status == "ok"
    assert result["text"].startswith("Example Domain\n\nThis domain")
    assert result["chars"] == len(result["text"]) and result["truncated"] is False
    rig.cli.page = {"title": "t", "url": "https://example.com/", "text": "z" * 500}
    status, result, _ = rig.send("browse_read", {"op": "text", "tab": result["tab"], "max_chars": 120})
    assert result["chars"] == 500 and result["truncated"] is True and len(result["text"]) == 120


def test_read_open_without_text_and_flags(rig: Rig) -> None:
    rig.cli.respond = lambda tool, args: json.dumps({"tab": "9", "url": args.get("url"), "title": "T", "challenge": "cloudflare"})  # type: ignore[method-assign]
    status, result, _ = rig.send(
        "browse_read", {"op": "open", "url": "https://example.com", "allowed_origins": ["example.com"], "text": False}
    )
    assert status == "ok" and result["challenge"] == "cloudflare" and "text" not in result
    assert rig.cli.tools() == ["navigate"]
    assert rig.ctx.ui.is_open("browse:notice-9")


def test_scroll_variants_and_wait_ms(rig: Rig) -> None:
    tab = _open_act(rig)
    for to, want in (("up", {"deltaY": -800}), ("top", {"to": "top"}), ("bottom", {"to": "bottom"})):
        rig.send("browse_act", {"op": "scroll", "tab": tab, "to": to, "after": "none"})
        assert {k: v for k, v in rig.cli.last("scroll").items() if k in want} == want
    rig.send("browse_act", {"op": "wait", "tab": tab, "ms": 1500, "after": "none"})
    assert rig.cli.last("wait_for") == {"tab": int(tab), "ms": 1500, "timeout": 1500}
    status, result, _ = rig.send("browse_act", {"op": "scroll", "tab": tab, "to": "sideways"})
    assert (status, result["code"]) == ("error", "bad_args")


def test_open_failure_closes_the_half_open_tab(rig: Rig) -> None:
    rig.cli.fail["navigate"] = (1, "", "browse: Opened tab 55, but loading https://example.com failed: net::ERR")
    status, result, message = rig.send("browse_read", {"op": "open", "url": "https://example.com", "allowed_origins": ["example.com"]})
    assert (status, result["code"]) == ("error", "browse_error")
    assert "Opened tab 55" in message
    assert rig.cli.last("tabs") == {"action": "close", "tab": 55}
    assert "55" not in rig.browse.tabs


def test_not_connected_maps_to_browse_not_running(rig: Rig) -> None:
    rig.cli.fail["navigate"] = (2, "", "browse: extension not connected")
    status, result, _ = rig.send("browse_read", {"op": "open", "url": "https://example.com", "allowed_origins": ["example.com"]})
    assert (status, result) == ("error", {"op": "open", "code": "browse_not_running"})


def test_gone_tab_is_forgotten(rig: Rig) -> None:
    tab = _open_read(rig)
    rig.cli.fail["snapshot"] = (1, "", f"browse: no tab {tab}")
    status, _r, _m = rig.send("browse_read", {"op": "snapshot", "tab": tab})
    assert status == "error" and tab not in rig.browse.tabs


# ------------------------------------------------------------------ safety: toggle + capabilities


def test_toggle_off_denies_everything(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    assert rig.reg.is_enabled("browse") is False  # default off
    for tool, args in (
        ("browse_read", {"op": "open", "url": "https://example.com", "allowed_origins": ["example.com"]}),
        ("browse_act", {"op": "click", "tab": "1", "ref": "e1"}),
        ("browse_run", {"recipe": "x", "sha256": "0" * 64}),
    ):
        status, result, _ = rig.send(tool, args)
        assert status == "denied" and result["code"] == "user_denied"
    assert rig.cli.calls == []


def test_toggle_is_persisted(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.lend()
    again = CommandRegistry(config={"device": {"start_threads": False}}, entry_points=False, state_path=tmp_path / "commands.json")
    assert again.is_enabled("browse") is True


def test_capabilities_follow_toggle_and_connection(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    t = [0.0]
    rig.browse.mono = lambda: t[0]
    from pawn_assistant.server_api import CALL_CAPABILITIES, MEDIA_CAPABILITIES

    media = rig.dev.media()
    base = list(DESKTOP_CAPABILITIES) + list(CALL_CAPABILITIES) + (list(MEDIA_CAPABILITIES) if media and media.available() else [])
    assert rig.dev.capabilities() == base
    rig.lend()
    assert rig.dev.capabilities() == base + list(BROWSE_CAPABILITIES)
    assert rig.dev.sync_capabilities() is True
    assert rig.dev.client.updates[-1] == {"capabilities": base + list(BROWSE_CAPABILITIES)}
    assert rig.dev.sync_capabilities() is False  # unchanged → no PUT
    rig.cli.connected = False
    assert rig.dev.capabilities() == base + list(BROWSE_CAPABILITIES)  # cached
    t[0] += 61
    assert rig.dev.sync_capabilities() is True
    assert rig.dev.client.updates[-1] == {"capabilities": base}
    rig.cli.connected = True
    t[0] += 61
    rig.dev.sync_capabilities()
    rig.lend(False)
    assert rig.dev.sync_capabilities() is True
    assert rig.dev.client.updates[-1] == {"capabilities": base}


def test_toggle_change_kicks_capability_check(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.reg.add_listener(rig.dev._on_modules_changed)
    rig.dev._caps_checked = rig.dev.mono()
    rig.lend()
    assert rig.dev._kick.is_set() and rig.dev._caps_checked < 0


# ------------------------------------------------------------------ safety: tabs, origins


def test_foreign_tabs_are_refused(rig: Rig) -> None:
    for tool, args in (
        ("browse_read", {"op": "text", "tab": "123"}),
        ("browse_read", {"op": "close", "tab": "123"}),
        ("browse_act", {"op": "click", "tab": "123", "ref": "e1"}),
        ("browse_act", {"op": "scroll", "tab": "123", "to": "down"}),
    ):
        status, result, _ = rig.send(tool, args)
        assert (status, result["code"]) == ("denied", "user_denied"), (tool, args)
    assert rig.cli.calls == []


def test_closed_tab_is_no_longer_owned(rig: Rig) -> None:
    tab = _open_read(rig)
    assert rig.send("browse_read", {"op": "close", "tab": tab})[0] == "ok"
    assert rig.send("browse_read", {"op": "text", "tab": tab})[0] == "denied"


def test_open_requires_allowed_origins(rig: Rig) -> None:
    for extra in ({}, {"allowed_origins": []}, {"allowed_origins": "example.com"}, {"allowed_origins": ["other.org"]}):
        status, result, _ = rig.send("browse_read", {"op": "open", "url": "https://example.com", **extra})
        assert (status, result["code"]) == ("error", "bad_args"), extra
    assert rig.cli.calls == []


def test_onion_sites_are_refused(rig: Rig) -> None:
    args = {"op": "open", "url": "http://abc.onion/", "allowed_origins": ["abc.onion"]}
    status, result, message = rig.send("browse_read", args)
    assert (status, result["code"]) == ("denied", "user_denied")
    assert "Tor" in str(message)
    assert rig.cli.calls == []


def test_goto_stays_inside_the_tab_allowlist(rig: Rig) -> None:
    tab = _open_act(rig)
    status, result, _ = rig.send("browse_act", {"op": "goto", "tab": tab, "url": "https://evil.example/"})
    assert (status, result["code"]) == ("denied", "user_denied")
    assert rig.cli.tools() == ["navigate", "snapshot"]


def test_local_deny_and_allow_lists(tmp_path: Path) -> None:
    rig = Rig(tmp_path, {"deny_hosts": ["bank.example"], "allow_hosts": []})
    rig.lend()
    status, result, _ = rig.send("browse_read", {"op": "open", "url": "https://www.bank.example/login", "allowed_origins": ["www.bank.example"]})
    assert (status, result["code"]) == ("denied", "user_denied")
    rig2 = Rig(tmp_path, {"allow_hosts": ["wikipedia.org"]})
    rig2.lend()
    assert rig2.send("browse_read", {"op": "open", "url": "https://example.com", "allowed_origins": ["example.com"]})[0] == "denied"
    assert _open_act(rig2)
    assert rig.cli.calls == []


# ------------------------------------------------------------------ safety: confirmations


@pytest.mark.parametrize("answer", ["deny", None])
def test_action_denied_or_unanswered(rig: Rig, answer) -> None:
    tab = _open_act(rig)
    rig.answer = answer
    status, result, _ = rig.send("browse_act", {"op": "click", "tab": tab, "ref": "e9"})
    assert (status, result["code"]) == ("denied", "user_denied")
    assert "click" not in rig.cli.tools()
    ask = rig.asks[-1]
    assert ask["rows"]["site"] == "en.wikipedia.org" and ask["rows"]["action"] == "click"
    assert ask["rows"]["target"] == 'link "Next page" [ref=e9]'


def test_non_mutating_ops_need_no_prompt(rig: Rig) -> None:
    tab = _open_act(rig)
    for args in (
        {"op": "scroll", "tab": tab, "to": "down"},
        {"op": "back", "tab": tab, "after": "none"},
        {"op": "goto", "tab": tab, "url": "https://en.wikipedia.org/wiki/OpenCode"},
        {"op": "wait", "tab": tab, "text": "Results", "ms": 2000},
    ):
        assert rig.send("browse_act", args)[0] == "ok"
    assert rig.asks == []


def test_trusted_host_and_allow_on_site(tmp_path: Path) -> None:
    rig = Rig(tmp_path, {"trusted_hosts": ["wikipedia.org"]})
    rig.lend()
    tab = _open_act(rig)
    assert rig.send("browse_act", {"op": "click", "tab": tab, "ref": "e9"})[0] == "ok"
    assert rig.asks == []

    rig2 = Rig(tmp_path)
    rig2.lend()
    tab = _open_act(rig2)
    rig2.answer = "allow_site"
    assert rig2.send("browse_act", {"op": "click", "tab": tab, "ref": "e9"})[0] == "ok"
    assert rig2.send("browse_act", {"op": "select", "tab": tab, "ref": "e7", "value": "Price"})[0] == "ok"
    assert len(rig2.asks) == 1


def test_password_fields_are_refused(rig: Rig) -> None:
    tab = _open_act(rig)
    for args in (
        {"op": "fill", "tab": tab, "ref": "e5", "value": "hunter2"},
        {"op": "type", "tab": tab, "ref": "e5", "text": "hunter2"},
        {"op": "fill", "tab": tab, "selector": "input[type=password]", "value": "hunter2"},
    ):
        status, result, message = rig.send("browse_act", args)
        assert (status, result["code"]) == ("denied", "user_denied") and "password" in message
    assert rig.asks == [] and "fill" not in rig.cli.tools() and "type" not in rig.cli.tools()


def test_unknown_target_always_asks_even_when_trusted(tmp_path: Path) -> None:
    rig = Rig(tmp_path, {"trusted_hosts": ["en.wikipedia.org"]})
    rig.lend()
    tab = _open_act(rig)
    assert rig.send("browse_act", {"op": "type", "tab": tab, "text": "hello"})[0] == "ok"
    assert len(rig.asks) == 1 and rig.asks[0]["warn"] is True
    assert all(b["action"] != "allow_site" for b in rig.asks[0]["buttons"])


def test_real_hud_prompt_answer_and_timeout(tmp_path: Path) -> None:
    ctx = CommandContext()
    reg = CommandRegistry(config={"browse": {}}, entry_points=False, state_path=None)
    CommandRouter(ctx=ctx, registry=reg)
    browse = reg.get("browse")
    opened: list[str] = []
    ctx.ui.emit = lambda p: opened.append(p["id"]) if p.get("op") == "open" else None

    def click_allow() -> None:
        for _ in range(200):
            if opened:
                reg.ui_action(opened[-1], "allow", {})
                return
            threading.Event().wait(0.005)

    t = threading.Thread(target=click_allow)
    t.start()
    assert browse.ask({"question": "?"}, 2.0) == "allow"
    t.join()
    assert not ctx.ui.is_open(opened[-1])
    assert browse.ask({"question": "?"}, 0.05) is None


# ------------------------------------------------------------------ browse_run


def _recipe(**over: Any) -> dict[str, Any]:
    r = {
        "slug": "hn-front-page",
        "name": "HN front page",
        "sha256": "ignored-by-the-device",
        "start_url": VECTOR["start_url"],
        "origins": VECTOR["origins"],
        "read_only": VECTOR["read_only"],
        "id_field": "id",
        "steps": ["open the front page", "read every row"],
        "script": VECTOR["script"],
    }
    r.update(over)
    return r


def _run_args(**over: Any) -> dict[str, Any]:
    return {"recipe": "hn-front-page", "sha256": VECTOR["sha256"], "dry_run": False, "timeout_s": 60, **over}


def test_run_asks_once_then_remembers(rig: Rig, tmp_path: Path) -> None:
    rig.dev.client.recipes["hn-front-page"] = _recipe()
    status, result, _ = rig.send("browse_run", _run_args())
    assert status == "ok"
    want = next(c for c in CASES["commands"] if c["tool"] == "browse_run" and "result" in c)["result"]
    assert set(result) == set(want)
    assert result["output"]  # recipe output passes through untouched
    assert result["output"] == rig.cli.script_output and result["sha256"] == VECTOR["sha256"]
    assert result["url"] == VECTOR["start_url"] and result["title"] == "Hacker News"
    assert rig.cli.tools() == ["navigate", "execute", "tabs"]
    nav = rig.cli.calls[0][1]
    assert nav["readOnly"] is True and nav["allowedOrigins"] == ["news.ycombinator.com"] and nav["group"] == "pawn"
    assert rig.cli.calls[1][1] == {"code": VECTOR["script"], "tab": 777, "timeoutMs": 60000}
    assert rig.cli.calls[2][1] == {"action": "close", "tab": 777}
    assert not rig.browse.tabs
    saved = json.loads((tmp_path / "approved-recipes.json").read_text())
    assert saved[VECTOR["sha256"]]["slug"] == "hn-front-page" and saved[VECTOR["sha256"]]["read_only"] is True
    assert len(rig.asks) == 1 and rig.asks[0]["steps"] == ["open the front page", "read every row"]
    assert rig.send("browse_run", _run_args())[0] == "ok"
    assert len(rig.asks) == 1


def test_run_closes_tab_when_script_fails(rig: Rig) -> None:
    rig.dev.client.recipes["hn-front-page"] = _recipe()
    rig.cli.fail["execute"] = (1, "", "browse: TypeError: x is undefined")
    status, result, _ = rig.send("browse_run", _run_args())
    assert (status, result["code"]) == ("error", "browse_error")
    assert rig.cli.calls[-1] == ("tabs", {"action": "close", "tab": 777})


def test_run_hash_mismatch_is_recipe_changed(rig: Rig) -> None:
    rig.dev.client.recipes["hn-front-page"] = _recipe(script=VECTOR["script"] + " // more", sha256=VECTOR["sha256"])
    status, result, _ = rig.send("browse_run", _run_args())
    assert (status, result) == ("error", {"op": "run", "code": "recipe_changed"})
    assert rig.cli.calls == [] and rig.asks == []


def test_run_forbidden_script_is_bad_recipe(rig: Rig) -> None:
    script = "const p = await context.newPage(); return 1;"
    rig.dev.client.recipes["evil"] = _recipe(slug="evil", script=script)
    digest = recipe_hash(script, VECTOR["start_url"], VECTOR["origins"], True)
    status, result, _ = rig.send("browse_run", _run_args(recipe="evil", sha256=digest))
    assert (status, result["code"]) == ("error", "bad_recipe")
    assert rig.cli.calls == [] and rig.asks == []


def test_run_missing_recipe_is_bad_recipe(rig: Rig) -> None:
    status, result, _ = rig.send("browse_run", _run_args(recipe="nope"))
    assert (status, result["code"]) == ("error", "bad_recipe")


@pytest.mark.parametrize("answer,code", [("deny", "user_denied"), (None, "not_approved")])
def test_run_unapproved_recipe_denied(rig: Rig, answer, code) -> None:
    rig.dev.client.recipes["hn-front-page"] = _recipe()
    rig.answer = answer
    status, result, _ = rig.send("browse_run", _run_args(dry_run=True))
    assert (status, result["code"]) == ("denied", code)
    assert rig.cli.calls == []


def test_dry_run_still_asks_and_run_once_is_not_remembered(rig: Rig, tmp_path: Path) -> None:
    rig.dev.client.recipes["hn-front-page"] = _recipe(read_only=False)
    digest = recipe_hash(VECTOR["script"], VECTOR["start_url"], VECTOR["origins"], False)
    rig.answer = "allow_once"
    status, result, _ = rig.send("browse_run", _run_args(sha256=digest, dry_run=True))
    assert status == "ok" and result["dry_run"] is True
    assert rig.asks[0]["warn"] is True and "not read-only" in rig.asks[0]["rows"]["mode"].lower()
    assert rig.cli.calls[0][1]["readOnly"] is False
    assert not (tmp_path / "approved-recipes.json").exists()


def test_too_large_result(rig: Rig) -> None:
    rig.dev.client.recipes["hn-front-page"] = _recipe()
    rig.cli.script_output = ["x" * 1000] * 300
    status, result, _ = rig.send("browse_run", _run_args())
    assert (status, result) == ("error", {"op": "run", "code": "too_large"})


def test_browse_commands_run_off_the_stream_thread(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    jobs: list[Callable[[], Any]] = []
    rig.dev.spawn = jobs.append
    rig.dev.dispatch({"id": "b1", "tool": "browse_read", "args": {"op": "text", "tab": "1"}})
    rig.dev.dispatch({"id": "s1", "tool": "speak", "args": {"text": "ciao"}})
    assert [r[0] for r in rig.dev.client.results] == ["s1"]
    jobs.pop()()
    assert rig.dev.client.results[-1][:2] == ("b1", "denied")


# ------------------------------------------------------------------ tab ids and links


def test_tab_value() -> None:
    assert tab_value("450696464") == 450696464
    assert tab_value(" 12 ") == 12
    assert tab_value(450696464) == 450696464
    assert tab_value("work-mail") == "work-mail"


def test_numeric_tabs_reach_browse_as_ints(rig: Rig) -> None:
    """Browse 0.2.x refuses all-digit string tabs; every call must carry an int."""
    tab = _open_read(rig)
    assert tab == READ_TAB  # back to pawn-server as a string
    for args in ({"op": "text", "tab": tab}, {"op": "snapshot", "tab": tab}, {"op": "close", "tab": tab}):
        status, result, message = rig.send("browse_read", args)
        assert status == "ok", (args, result, message)
        assert result["tab"] == READ_TAB
    tabbed = [a["tab"] for _t, a in rig.cli.calls if "tab" in a]
    assert tabbed and all(isinstance(t, int) for t in tabbed), tabbed
    assert [t for t, _ in rig.cli.calls] == ["navigate", "execute", "execute", "snapshot", "tabs"]
    assert not rig.browse.tabs


def test_tab_ownership_ignores_int_vs_string(rig: Rig) -> None:
    tab = _open_act(rig)
    status, result, _ = rig.send("browse_act", {"op": "scroll", "tab": int(tab), "to": "down", "after": "none"})
    assert status == "ok" and result["tab"] == tab
    assert rig.cli.last("scroll")["tab"] == int(tab)


def test_failed_open_closes_numeric_tab_as_int(rig: Rig) -> None:
    rig.cli.fail["navigate"] = (1, "", "browse: Opened tab 123, but loading https://example.com/ failed: timeout")
    status, _result, _ = rig.send("browse_read", {"op": "open", "url": "https://example.com", "allowed_origins": ["example.com"]})
    assert status == "error"
    assert rig.cli.last("tabs") == {"action": "close", "tab": 123}


def test_page_text_carries_clean_links(rig: Rig) -> None:
    raw = [
        ["Hacker News", "https://news.ycombinator.com/news"],
        ["dup", "https://news.ycombinator.com/news"],
        ["run me", "javascript:alert(1)"],
        ["", "https://example.com/empty"],
        ["   ", "https://example.com/blank"],
        ["mail", "mailto:x@example.com"],
        ["  Spaced\n  text  ", "https://example.com/spaced"],
    ] + [[f"item {i}", f"https://example.com/{i}"] for i in range(200)]
    rig.cli.page = {**rig.cli.page, "links": raw}
    status, result, _ = rig.send("browse_read", {"op": "open", "url": "https://example.com", "allowed_origins": ["example.com"]})
    assert status == "ok"
    links = result["links"]
    assert len(links) == MAX_LINKS == 120
    assert links[0] == ["Hacker News", "https://news.ycombinator.com/news"]
    assert links[1] == ["Spaced text", "https://example.com/spaced"]
    assert links[2] == ["item 0", "https://example.com/0"]
    urls = [u for _t, u in links]
    assert len(set(urls)) == len(urls) and all(u.startswith(("http://", "https://")) for u in urls)

    status, result, _ = rig.send("browse_read", {"op": "text", "tab": result["tab"]})
    assert len(result["links"]) == 120

    tab = _open_act(rig)
    status, result, _ = rig.send("browse_act", {"op": "scroll", "tab": tab, "to": "down", "after": "text"})
    assert status == "ok" and result["links"][0] == ["Hacker News", "https://news.ycombinator.com/news"]
    status, result, _ = rig.send("browse_act", {"op": "scroll", "tab": tab, "to": "down", "after": "snapshot"})
    assert "links" not in result


def test_no_links_no_field(rig: Rig) -> None:
    rig.cli.page = {**rig.cli.page, "links": [["x", "javascript:void(0)"]]}
    status, result, _ = rig.send("browse_read", {"op": "open", "url": "https://example.com", "allowed_origins": ["example.com"]})
    assert status == "ok" and "links" not in result
    assert clean_links(None) == [] and clean_links([{"text": "A", "url": "https://a.example/"}]) == [["A", "https://a.example/"]]


def test_page_text_script_collects_links() -> None:
    assert "querySelectorAll('a[href]')" in PAGE_TEXT and "links" in PAGE_TEXT
    assert "replace(/\\s+/g, ' ')" in PAGE_TEXT  # a real JS regex, not an escaped "s"
