"""Workflows and Watch me on this desktop: ``browse_flow`` / ``browse_demonstrate``.

Port of pawnai ``pawn_server/core/browser/workflows.py`` and
``demonstrate.py``; the workflow hash is checked against
``tests/contracts/browse/hash.json`` (``workflow_vector``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_browse import FakeBrowse, Rig

from pawn_assistant.commands.builtin.browse import flows
from pawn_assistant.server_api import BROWSE_CAPABILITIES

CONTRACT = Path(__file__).parent / "contracts" / "browse"
VECTOR = json.loads((CONTRACT / "hash.json").read_text(encoding="utf-8"))["workflow_vector"]
SLUG = "m365-copilot"
TAB = "901"


class FlowBrowse(FakeBrowse):
    """Answers the workflow scripts by what they contain."""

    def __init__(self) -> None:
        super().__init__()
        self.answer = {"count": 2, "text": "You have 3 unread mails today.", "started": True, "stable": True, "timed_out": False}
        self.state = {"count": 1, "texts": ["Hi, how can I help?"]}
        self.is_password = False

    def respond(self, tool: str, args: dict[str, Any]) -> str:
        if tool == "navigate" and "tab" not in args:
            return f"tab: {TAB}\n" + json.dumps({"tab": int(TAB), "url": args["url"], "title": "Copilot"}) + "\n"
        if tool == "demonstrate":
            return json.dumps(
                {
                    "startedUrl": "https://m365.cloud.microsoft/chat",
                    "steps": [
                        {"kind": "fill", "selector": "div[role=\"textbox\"]", "value": "hello"},
                        {"kind": "fill", "selector": "#passwd", "value": "hunter2"},
                    ],
                    "summary": "2 steps",
                }
            )
        if tool == "execute":
            code = args["code"]
            if "const BEFORE =" in code:
                return json.dumps(self.answer)
            if "const AFTER =" in code:
                return json.dumps({"count": 1, "text": "slot text", "timed_out": False})
            if "return { ready" in code:
                return json.dumps({"ready": True})
            if "out[k] = document.querySelectorAll" in code:
                return json.dumps({"input": 1, "answer": 1, "new_chat": 1})
            if "toLowerCase() === 'password'" in code:
                return json.dumps(self.is_password)
            if "opts.timeoutMs" in code:
                return json.dumps({"selector": "div[role=\"textbox\"]", "group": "div.box", "group_count": 1})
            if "texts: pick.map" in code:
                return json.dumps(self.state)
        return super().respond(tool, args)


def _recipe(**changes: Any) -> dict[str, Any]:
    recipe = {k: v for k, v in VECTOR.items() if k != "sha256"}
    recipe.update(slug=SLUG, name="M365 Copilot", steps=[], id_field="")
    recipe.update(changes)
    return recipe


@pytest.fixture
def rig(tmp_path: Path):
    r = Rig(tmp_path)
    r.cli = FlowBrowse()
    r.browse.bridge.runner = r.cli
    r.lend()
    r.dev.client.recipes[SLUG] = _recipe()
    r.progress: list[tuple[str, dict]] = []
    r.dev.client.progress = lambda cid, body: r.progress.append((cid, body))
    yield r
    r.reg.shutdown()


def _ask(rig: Rig, **extra: Any) -> tuple[str, dict, str]:
    args = {"op": "ask", "workflow": SLUG, "sha256": VECTOR["sha256"], "params": {}, "text": "Summarise my unread mail of today", "new_chat": False, "timeout_s": 60}
    args.update(extra)
    return rig.send("browse_flow", args)


def test_workflow_hash_matches_the_server() -> None:
    assert flows.workflow_hash(_recipe()) == VECTOR["sha256"]
    assert "browse_flow" in BROWSE_CAPABILITIES and "browse_demonstrate" in BROWSE_CAPABILITIES


def test_ask_opens_a_tab_asks_once_and_returns_only_the_answer(rig: Rig) -> None:
    status, result, message = _ask(rig)
    assert status == "ok", message
    assert result["opened"] is True and result["tab"] == TAB
    assert result["read"]["text"] == "You have 3 unread mails today."
    assert "workflow" in rig.asks[0]["question"]  # first use: approve the workflow
    assert "fill" in rig.asks[1]["question"] and rig.asks[1]["rows"]["value"].startswith("Summarise")
    fill = rig.cli.last("fill")
    assert fill["selector"] == VECTOR["slots"]["input"]["selector"] and fill["submit"] is True
    nav = rig.cli.last("navigate")
    assert nav["url"] == VECTOR["start_url"] and nav["allowedOrigins"] == ["m365.cloud.microsoft"]
    assert "tabs" not in rig.cli.tools()  # the tab stays open for follow-ups

    rig.asks.clear()
    status, again, _ = _ask(rig, tab=TAB, new_chat=True)
    assert status == "ok" and again["opened"] is False and again["new_chat"] is True
    assert len(rig.asks) == 1  # approved: only the send is confirmed
    assert rig.cli.last("click")["selector"] == VECTOR["slots"]["new_chat"]["selector"]


def test_denied_question_is_never_typed(rig: Rig) -> None:
    _ask(rig)  # approve the workflow
    fills = rig.cli.tools().count("fill")
    rig.answer = "deny"
    status, result, _ = _ask(rig, tab=TAB)
    assert status == "denied" and result["code"] == "user_denied"
    assert rig.cli.tools().count("fill") == fills


def test_changed_workflow_is_refused(rig: Rig) -> None:
    rig.dev.client.recipes[SLUG] = _recipe(slots={**VECTOR["slots"], "input": {"selector": "textarea", "role": "write", "method": "fill"}})
    status, result, message = _ask(rig)
    assert status == "error" and result["code"] == "recipe_changed", message
    assert "navigate" not in rig.cli.tools()


def test_password_input_is_refused(rig: Rig) -> None:
    rig.cli.is_password = True
    status, result, message = _ask(rig)
    assert status == "denied" and "password" in message
    assert result["code"] == "user_denied"
    assert "fill" not in rig.cli.tools()
    assert rig.cli.last("tabs")["action"] == "close"  # the tab it opened is closed again


def test_open_write_read_close_on_named_slots(rig: Rig) -> None:
    base = {"workflow": SLUG, "sha256": VECTOR["sha256"], "timeout_s": 60}
    status, opened, message = rig.send("browse_flow", {**base, "op": "open", "params": {}, "dry_run": False})
    assert status == "ok", message
    assert opened["slots"] == {"input": 1, "answer": 1, "new_chat": 1}
    tab = opened["tab"]
    status, _, _ = rig.send("browse_flow", {**base, "op": "write", "tab": tab, "slot": "input", "text": "hi", "submit": True})
    assert status == "ok" and rig.cli.last("fill")["value"] == "hi"
    status, read, _ = rig.send("browse_flow", {**base, "op": "read", "tab": tab, "slot": "answer", "mode": "last"})
    assert status == "ok" and read["read"]["text"] == "slot text"
    status, bad, _ = rig.send("browse_flow", {**base, "op": "click", "tab": tab, "slot": "answer"})
    assert status == "error" and bad["code"] == "bad_slot"
    status, _, _ = rig.send("browse_flow", {"op": "close", "tab": tab, "timeout_s": 60})
    assert status == "ok" and tab not in rig.browse.tabs


def test_dry_run_closes_its_tab(rig: Rig) -> None:
    status, result, _ = rig.send(
        "browse_flow", {"op": "open", "workflow": SLUG, "sha256": VECTOR["sha256"], "params": {}, "dry_run": True, "timeout_s": 60}
    )
    assert status == "ok" and result["dry_run"] is True
    assert rig.cli.last("tabs")["action"] == "close"


def test_login_wall_answers_needs_human_and_keeps_the_tab(rig: Rig) -> None:
    orig = rig.cli.respond

    def login(tool: str, args: dict[str, Any]) -> str:
        if tool == "navigate" and "tab" not in args:
            return json.dumps({"tab": int(TAB), "url": "https://login.microsoftonline.com/common/oauth2/authorize"})
        return orig(tool, args)

    rig.cli.respond = login  # type: ignore[method-assign]
    status, result, message = _ask(rig)
    assert status == "error" and result["code"] == "needs_human", message
    assert "tabs" not in rig.cli.tools() and TAB in rig.browse.tabs


def test_watch_me_record_reports_the_tab_and_scrubs_secrets(rig: Rig) -> None:
    status, result, message = rig.send(
        "browse_demonstrate",
        {"op": "record", "url": "https://m365.cloud.microsoft/chat", "allowed_origins": ["m365.cloud.microsoft"], "message": "", "timeout_s": 900},
    )
    assert status == "ok", message
    assert rig.progress and rig.progress[0][1]["phase"] == "recording" and rig.progress[0][1]["tab"] == TAB
    assert rig.progress[0][0].startswith("c")  # the command id
    assert rig.cli.last("navigate")["keepOpen"] is True
    assert rig.cli.last("demonstrate")["timeoutSeconds"] == 900
    assert result["phase"] == "done" and result["started_url"].endswith("/chat")
    assert result["steps"][0]["value"] == "hello"
    assert result["steps"][1]["value"] == "" and result["steps"][1]["redacted"] is True
    assert TAB in rig.browse.tabs  # kept for marking areas

    status, picked, _ = rig.send("browse_demonstrate", {"op": "pick", "tab": TAB, "prompt": "Click the prompt box", "role": "write", "timeout_s": 180})
    assert status == "ok" and picked["pick"]["selector"] == 'div[role="textbox"]'
    status, _, _ = rig.send("browse_demonstrate", {"op": "close", "tab": TAB})
    assert status == "ok" and TAB not in rig.browse.tabs


def test_watch_me_refuses_foreign_tabs(rig: Rig) -> None:
    status, result, _ = rig.send("browse_demonstrate", {"op": "pick", "tab": "12345", "role": "read", "prompt": "x", "timeout_s": 60})
    assert status == "denied" and result["code"] == "user_denied"


def test_recorded_chat_workflow_can_be_asked(rig: Rig) -> None:
    """Watch me records a chat page as kind workflow; input + answer is enough."""
    slots = {**VECTOR["slots"], "send": {"selector": "button[aria-label=\"Send\"]", "role": "click"}}
    recipe = _recipe(kind="workflow", slots=slots, params=[{"name": "text", "description": "", "required": True}])
    rig.dev.client.recipes["chat"] = recipe
    status, result, message = _ask(rig, workflow="chat", sha256=flows.workflow_hash(recipe))
    assert status == "ok", message
    assert result["read"]["text"].startswith("You have 3 unread")
    plain = _recipe(kind="workflow", slots={"send": slots["send"]})
    rig.dev.client.recipes["plain"] = plain
    status, result, _ = _ask(rig, workflow="plain", sha256=flows.workflow_hash(plain))
    assert status == "error" and result["code"] == "bad_recipe"
