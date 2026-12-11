"""Code sent to the browser for workflows and Watch me.

A straight port of pawnai ``pawn_server/core/browser/workflows.py`` (slot
reads, page-agent answers) and ``demonstrate.py`` (the area picker), so a
workflow behaves the same on this desktop as on Pawn's server browser. Keep
them in step with the server: the scripts are part of the contract.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Optional
from urllib.parse import urlparse

ASK_WAIT_MS = 120_000
DEFAULT_RECORD_S = 900
DEFAULT_PICK_S = 180
WORKFLOW_KINDS = ("workflow", "page_agent")

LOGIN_HOSTS = (
    "login.microsoftonline.com",
    "login.live.com",
    "login.microsoft.com",
    "accounts.google.com",
    "github.com/login",
    "auth0.com",
    "okta.com",
)
_LOGIN_PATH = re.compile(r"/(log-?in|sign-?in|signon|sso|oauth2?|authorize|auth)(/|$|\?)", re.I)


def workflow_hash(recipe: dict[str, Any]) -> str:
    """The approved identity of a workflow note (pawnai ``recipe_hash``).

    The four recipe keys of ``contracts/browse/hash.json`` plus ``kind``,
    ``params``, ``slots`` (selectors included) and ``run``."""
    payload: dict[str, Any] = {
        "script": str(recipe.get("script") or "").strip(),
        "start_url": str(recipe.get("start_url") or ""),
        "origins": sorted(str(o) for o in (recipe.get("origins") or [])),
        "read_only": bool(recipe.get("read_only", True)),
        "kind": recipe.get("kind"),
        "params": recipe.get("params") or [],
        "slots": recipe.get("slots") or {},
        "run": recipe.get("run") or [],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def askable(recipe: dict[str, Any]) -> bool:
    """A page agent, or any workflow with a write slot ``input`` and a read slot
    ``answer`` (a recorded chat page); pawnai ``Recipe.is_askable``."""
    if recipe.get("kind") == "page_agent":
        return True
    if recipe.get("kind") != "workflow":
        return False
    slots = recipe.get("slots") or {}
    inp, ans = slots.get("input") or {}, slots.get("answer") or {}
    return inp.get("role") == "write" and ans.get("role") == "read"


def login_wall(start_url: str, nav: dict[str, Any]) -> str:
    """Why the page *nav* landed on needs a person (a login or a bot check), else ""."""
    final = str(nav.get("url") or "")
    if nav.get("challenge"):
        return f"the site showed a bot check at {final or start_url}"
    if not final:
        return ""
    start, end = urlparse(start_url), urlparse(final)
    host = (end.hostname or "").lower()
    if any(host == h or host.endswith("." + h) or f"{host}{end.path}".startswith(h) for h in LOGIN_HOSTS):
        return f"the site asked to sign in at {final}"
    if _LOGIN_PATH.search(end.path or "") and not _LOGIN_PATH.search(start.path or ""):
        return f"the site asked to sign in at {final}"
    return ""


def setup_code(script: str, params: dict[str, str]) -> str:
    """The setup script with a frozen ``params`` object in front."""
    return f"const params = Object.freeze({json.dumps(params)});\n{script.strip()}"


_SLEEP = (
    "const sleep = (ms) => (typeof page.waitForTimeout === 'function' "
    "? page.waitForTimeout(ms) : new Promise((r) => setTimeout(r, ms)));"
)


def _grab_expr(selector: str, mode: str) -> str:
    pick = {"last": "els.slice(-1)", "all": "els"}.get(mode, "els.slice(0, 1)")
    return (
        "(() => { const els = Array.from(document.querySelectorAll("
        + json.dumps(selector)
        + ")); const pick = "
        + pick
        + "; return { count: els.length, texts: pick.map((e) => "
        "((e.innerText || e.textContent || '') + '').trim()) }; })()"
    )


def count_code(selectors: dict[str, str]) -> str:
    """How many elements each named selector matches right now."""
    return (
        "return await page.evaluate("
        + json.dumps(
            "(() => { const sel = "
            + json.dumps(selectors)
            + "; const out = {}; for (const k of Object.keys(sel)) "
            "out[k] = document.querySelectorAll(sel[k]).length; return out; })()"
        )
        + ");"
    )


def slot_read_code(selector: str, mode: str = "text", *, after_count: Optional[int] = None, wait_ms: int = 20_000) -> str:
    """Read a slot. ``after_count``: wait for more matches than that first.
    ``stable``: read the last match once its text stops changing."""
    grab_mode = "last" if mode == "stable" else mode
    return "\n".join(
        [
            _SLEEP,
            f"const grab = () => page.evaluate({json.dumps(_grab_expr(selector, grab_mode))});",
            f"const AFTER = {json.dumps(after_count)};",
            f"const deadline = Date.now() + {int(wait_ms)};",
            "let cur = await grab();",
            "while ((cur.count === 0 || (AFTER !== null && cur.count <= AFTER)) && Date.now() < deadline) {",
            "  await sleep(500); cur = await grab();",
            "}",
            f"if ({json.dumps(mode == 'stable')}) {{",
            "  let same = 0; let last = JSON.stringify(cur.texts);",
            "  while (same < 3 && Date.now() < deadline) {",
            "    await sleep(700); cur = await grab();",
            "    const now = JSON.stringify(cur.texts);",
            "    if (now === last && cur.texts.join('') !== '') same += 1; else { same = 0; last = now; }",
            "  }",
            "}",
            "return { count: cur.count, text: cur.texts.join('\\n\\n'), timed_out: Date.now() >= deadline };",
        ]
    )


def answer_state_code(selector: str) -> str:
    """How many answer elements there are and the last one's text."""
    return "return await page.evaluate(" + json.dumps(_grab_expr(selector, "last")) + ");"


def answer_code(
    selector: str,
    *,
    before_count: int,
    before_last: str,
    question: str,
    wait_ms: int = ASK_WAIT_MS,
    quiet_ms: int = 1500,
) -> str:
    """Wait for the reply to a question and return only what is new."""
    grab = (
        "(() => { const els = Array.from(document.querySelectorAll("
        + json.dumps(selector)
        + ")); const t = (e) => ((e.innerText || e.textContent || '') + '').trim(); "
        "return { count: els.length, last: els.length ? t(els[els.length - 1]) : '', "
        "fresh: els.slice(" + str(max(0, int(before_count))) + ").map(t) }; })()"
    )
    return "\n".join(
        [
            _SLEEP,
            f"const grab = () => page.evaluate({json.dumps(grab)});",
            f"const BEFORE = {int(before_count)};",
            f"const BEFORE_LAST = {json.dumps(before_last)};",
            f"const QUESTION = {json.dumps(question.strip())};",
            f"const deadline = Date.now() + {int(wait_ms)};",
            "const started = (c) => c.fresh.some((x) => x && x !== QUESTION) || "
            "(c.count <= BEFORE && c.last !== BEFORE_LAST && c.last !== '' && c.last !== QUESTION);",
            "let cur = await grab();",
            "while (!started(cur) && Date.now() < deadline) { await sleep(500); cur = await grab(); }",
            "let same = 0; let snap = JSON.stringify([cur.count, cur.last]);",
            "while (started(cur) && same < 3 && Date.now() < deadline) {",
            f"  await sleep({int(quiet_ms)}); cur = await grab();",
            "  const now = JSON.stringify([cur.count, cur.last]);",
            "  if (now === snap) same += 1; else { same = 0; snap = now; }",
            "}",
            "let text = '';",
            "if (cur.count > BEFORE) {",
            "  text = cur.fresh.filter((x) => x && x !== QUESTION).join('\\n\\n');",
            "} else if (cur.last !== BEFORE_LAST) {",
            "  text = cur.last.startsWith(BEFORE_LAST) ? cur.last.slice(BEFORE_LAST.length).trim() : cur.last;",
            "}",
            "return { count: cur.count, text, started: started(cur), stable: same >= 3, timed_out: Date.now() >= deadline };",
        ]
    )


def ready_code(selector: str, wait_ms: int = 20_000) -> str:
    return "\n".join(
        [
            _SLEEP,
            f"const deadline = Date.now() + {int(wait_ms)};",
            f"const has = () => page.evaluate({json.dumps('!!document.querySelector(' + json.dumps(selector) + ')')});",
            "let ok = await has();",
            "while (!ok && Date.now() < deadline) { await sleep(500); ok = await has(); }",
            "return { ready: ok };",
        ]
    )


# ── Watch me: the area picker (pawnai demonstrate.py ``_PICK_FN``) ─────────

_PICK_FN = r"""(opts) => new Promise((resolve) => {
  const esc = (v) => CSS.escape(v);
  // Generated names: long numbers or hex, React/Ember ids, and CSS-in-JS atomic
  // classes such as Fluent UI's Griffel output ("f18zxyen", "r1qnnbg5").
  const dynamic = (v) => /\d{3,}|[a-f0-9]{8,}|^:r|__[a-z0-9_-]*\d|^ember|^react|^css-|^sc-/i.test(v) || /^(?=[a-z0-9]*\d)[a-z][a-z0-9]{4,8}$/.test(v);
  const ATTRS = ["data-tid", "data-testid", "data-test", "data-qa", "aria-label", "name", "placeholder", "role", "title"];
  const unique = (s) => { try { return document.querySelectorAll(s).length === 1; } catch (e) { return false; } };
  const count = (s) => { try { return document.querySelectorAll(s).length; } catch (e) { return 0; } };
  const attrSel = (el) => {
    const tag = el.tagName.toLowerCase();
    for (const a of ATTRS) {
      const v = el.getAttribute(a);
      if (v && v.length < 80 && !dynamic(v)) return `${tag}[${a}="${esc(v)}"]`;
    }
    return null;
  };
  const uniqueSel = (el) => {
    if (el.id && !dynamic(el.id) && unique("#" + esc(el.id))) return "#" + esc(el.id);
    const own = attrSel(el);
    if (own && unique(own)) return own;
    const parts = [];
    let n = el;
    while (n && n.nodeType === 1 && n !== document.documentElement && parts.length < 7) {
      let part = attrSel(n);
      if (!part) {
        part = n.tagName.toLowerCase();
        const sib = Array.from(n.parentElement ? n.parentElement.children : []).filter((c) => c.tagName === n.tagName);
        if (sib.length > 1) part += `:nth-of-type(${sib.indexOf(n) + 1})`;
      }
      parts.unshift(part);
      const s = parts.join(" > ");
      if (unique(s)) return s;
      n = n.parentElement;
    }
    return parts.join(" > ");
  };
  const classSel = (el) => {
    const cls = Array.from(el.classList).filter((c) => !dynamic(c)).slice(0, 2);
    return cls.length ? el.tagName.toLowerCase() + cls.map((c) => "." + esc(c)).join("") : null;
  };
  const groupSel = (el) => {
    const own = attrSel(el) || classSel(el);
    if (own) return own;
    // Only generated class names: name it by the nearest ancestor with a stable one.
    let n = el.parentElement;
    for (let i = 0; n && n !== document.body && i < 6; i += 1, n = n.parentElement) {
      const up = attrSel(n) || classSel(n);
      if (up && count(up) > 0) return up;
    }
    return el.tagName.toLowerCase();
  };
  const lift = (el) => {
    if (opts.role === "write") return el.closest("input, textarea, [contenteditable=''], [contenteditable='true'], [role='textbox']") || el;
    if (opts.role === "click") return el.closest("button, a[href], [role='button'], [role='link'], [role='menuitem'], [role='tab'], input[type='submit']") || el;
    return el;
  };
  const describe = (el) => {
    const group = groupSel(el);
    const role = el.getAttribute("role") || ({ BUTTON: "button", A: "link", INPUT: "textbox", TEXTAREA: "textbox", SELECT: "combobox" })[el.tagName] || (el.isContentEditable ? "textbox" : "");
    const name = (el.getAttribute("aria-label") || el.getAttribute("placeholder") || el.getAttribute("title") || "").trim();
    return {
      selector: uniqueSel(el),
      group,
      group_count: count(group),
      tag: el.tagName.toLowerCase(),
      role,
      name: name.slice(0, 120),
      text: ((el.innerText || el.value || el.textContent || "") + "").trim().slice(0, 300),
      editable: !!(el.isContentEditable || ["INPUT", "TEXTAREA"].includes(el.tagName)),
    };
  };
  const ours = new Set();
  const box = document.createElement("div");
  box.style.cssText = "position:fixed;pointer-events:none;z-index:2147483647;border:2px solid #ff3d7f;background:rgba(255,61,127,.12);border-radius:3px;left:-9px;top:-9px;width:0;height:0";
  const label = document.createElement("div");
  label.textContent = opts.prompt + "  (Esc cancels)";
  label.style.cssText = "position:fixed;top:10px;left:50%;transform:translateX(-50%);z-index:2147483647;background:#111;color:#fff;font:13px/1.3 system-ui,sans-serif;padding:7px 14px;border-radius:7px;pointer-events:none;box-shadow:0 2px 10px rgba(0,0,0,.4)";
  ours.add(box); ours.add(label);
  document.documentElement.append(box, label);
  const under = (e) => e.composedPath().find((n) => n instanceof Element && !ours.has(n));
  let cur = null;
  const move = (e) => {
    const t = under(e);
    if (!t) return;
    cur = lift(t);
    const r = cur.getBoundingClientRect();
    Object.assign(box.style, { left: r.left + "px", top: r.top + "px", width: r.width + "px", height: r.height + "px" });
  };
  const stop = (e) => { e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation(); };
  const swallowed = ["mousedown", "mouseup", "pointerdown", "pointerup", "dblclick", "submit"];
  let timer = null;
  const finish = (value) => {
    clearTimeout(timer);
    document.removeEventListener("mousemove", move, true);
    document.removeEventListener("click", click, true);
    document.removeEventListener("keydown", key, true);
    for (const ev of swallowed) document.removeEventListener(ev, stop, true);
    box.remove(); label.remove();
    resolve(value);
  };
  const click = (e) => { stop(e); const t = under(e); const el = t ? lift(t) : cur; if (el) finish(describe(el)); };
  const key = (e) => { if (e.key === "Escape") { stop(e); finish({ cancelled: true }); } };
  document.addEventListener("mousemove", move, true);
  document.addEventListener("click", click, true);
  document.addEventListener("keydown", key, true);
  for (const ev of swallowed) document.addEventListener(ev, stop, true);
  timer = setTimeout(() => finish({ timed_out: true }), opts.timeoutMs);
})"""


def pick_code(prompt: str, role: str, timeout_s: float = DEFAULT_PICK_S) -> str:
    """``execute`` code that lets the user point at one page area."""
    opts = {"prompt": prompt[:200], "role": role, "timeoutMs": int(timeout_s * 1000)}
    return f"return await page.evaluate({_PICK_FN}, {json.dumps(opts, ensure_ascii=False)});"
