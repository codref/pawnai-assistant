# Lend my browser to Pawn

Pawn (`pawn-server`) can use a real browser through **OpenCode Browse**
(`browse` CLI + Chromium extension + local relay). Besides its own headless
Chromium on the server, it can use **this desktop's browser**, with your
logins: the assistant receives `browse_read`, `browse_act` and `browse_run`
over the device command channel it already uses for `speak` / `notify` /
`timer_set`, and runs them against the Browse install on this machine.

Contract: pawnai `contracts/browse/` (copied to `tests/contracts/browse/`;
never edit the copies). Server side: pawnai `docs/BROWSE.md`.

## Setup

1. Register the laptop (`pawn-assistant device register`, see the README).
2. Install OpenCode Browse so `browse status --json` prints
   `{"connected": true, …}`. The CLI is looked up on `PATH`, then
   `~/.local/bin/browse`; set `commands.browse.binary` otherwise.
3. In the HUD, **MODULES → Lend my browser to Pawn → ON**. The switch is
   saved in the command state file and survives restarts.

Within a minute (or right away after the toggle) the assistant `PUT`s
`capabilities: [speak, notify, timer_set, browse_read, browse_act, browse_run]`.
When the switch is off or Browse disconnects, the browse tools are dropped
again.

From Pawn's chat: *"open example.com in my browser"*. By hand (shared API token):

```bash
curl -s -H "Authorization: Bearer $PAWN_TOKEN" -H 'Content-Type: application/json' \
  -X POST https://nvidiasol.codref.org:4000/v1/devices/$DEVICE_ID/commands \
  -d '{"tool":"browse_read","args":{"op":"open","url":"https://example.com","allowed_origins":["example.com"]}}'
```

## What runs where

| Tool | Ops | Browse calls |
| --- | --- | --- |
| `browse_read` | `open`, `text`, `snapshot`, `close` | `navigate {readOnly: true, allowedOrigins, group: "pawn"}`, page text via `execute`, `snapshot`, `tabs {action: close}` |
| `browse_act` | `open`, `click`, `fill`, `type`, `press`, `select`, `scroll`, `goto`, `back`, `wait` | the Browse tool of the same name (`goto`/`back` → `navigate`, `wait` → `wait_for`), then the page as an interactive `snapshot` (default), its text, or nothing (`after`) |
| `browse_run` | a stored recipe | `GET /v1/devices/{id}/recipes/{slug}`, `navigate` to its start URL, `execute` its script, always close the tab |

Code: `pawn_assistant/browse_bridge.py` (CLI wrapper, output parsing, recipe
hash) and `pawn_assistant/commands/builtin/browse/` (tools + safety). The
`device` plugin hands browse commands to it on a worker thread, so a pending
prompt never blocks `speak` or timers. Results over 200 kB are answered
`too_large`.

## Safety rules (enforced here, not trusted to the server)

The server may be compromised or fed a malicious page, and this browser holds
your real logins, so the laptop is the gatekeeper:

- **Toggle off** → nothing is advertised and every browse command is answered
  `denied` / `user_denied`. Turning it off also cancels open prompts and
  closes Pawn's tabs.
- **Only Pawn's tabs.** The assistant remembers the tab ids it opened (and
  popups they open). Any command naming another tab → `denied`. Ids are
  forgotten on `close` and when Browse reports the tab gone.
- **Origins.** Every `open` needs a non-empty `allowed_origins` that includes
  the URL's host; it is passed to Browse unchanged. `goto` must stay inside
  the tab's origins. `deny_hosts` (e.g. your bank) are never opened; a
  non-empty `allow_hosts` restricts opens to those hosts.
- **Confirm actions.** `click`, `fill`, `type`, `press`, `select` open a HUD
  prompt (site, action, target, value) with **Allow**, **Allow on this site**
  (until restart) and **Deny**. No answer in `confirm_timeout_s` (25 s) →
  deny. Hosts in `trusted_hosts` skip the prompt. `open`, `scroll`, `back`,
  `goto` and `wait` need none.
- **No passwords.** `fill` / `type` into a target whose snapshot line or
  selector looks like a password / PIN / one-time-code field is refused. When
  the target is unknown (no ref in the last snapshot, or typing into whatever
  has focus), the prompt is shown even on trusted hosts.
- **Recipes need your approval on this machine**, dry run or not. The device
  recomputes the hash itself (never trusting the server's `sha256` field):
  a different hash → `recipe_changed`; a script using a forbidden name
  (`context.`, `newPage`, `require(`, …) → `bad_recipe`. An unknown hash opens
  a prompt with the recipe's name, start URL, origins, steps and — in red —
  whether it can change things (`read_only: false`). **Approve** stores it,
  **Run once** doesn't, **Deny** → `user_denied`, no answer → `not_approved`.

### Approved recipes file

`~/.config/pawn-assistant/approved-recipes.json` (0600; path:
`commands.browse.approved_recipes`):

```json
{
  "52f8caa9…0e77": {
    "slug": "hn-front-page",
    "name": "HN front page",
    "start_url": "https://news.ycombinator.com/",
    "origins": ["news.ycombinator.com"],
    "read_only": true,
    "approved_at": 1764756000
  }
}
```

Delete an entry to revoke it. A recipe whose script, start URL, origins or
read-only flag changes has a new hash and asks again.

## Captcha and login walls

When `navigate` reports a `challenge`, the HUD shows **PAWN NEEDS YOU** and
the result carries `challenge` so the agent can tell you. With
`commands.browse.handoff_s > 0` the assistant also runs `browse handoff` for
that long (max 30 s, the server waits ~40 s) and answers `needs_human` if
nobody finishes.

## Settings (`commands.browse`)

| Key | Default | |
| --- | --- | --- |
| `binary` | `browse` on PATH, else `~/.local/bin/browse` | CLI path |
| `trusted_hosts` | `[]` | actions here run without a prompt |
| `deny_hosts` | `[]` | never opened |
| `allow_hosts` | `[]` | non-empty: only these may be opened |
| `confirm_timeout_s` | 25 | unanswered action prompt → deny |
| `recipe_confirm_timeout_s` | 45 | unanswered recipe prompt → `not_approved` |
| `timeout_ms` | 20000 | default per Browse call (capped at 35 s) |
| `handoff_s` | 0 | captcha/login handoff length |
| `approved_recipes` | `~/.config/pawn-assistant/approved-recipes.json` | |

`commands.device.capabilities_s` (60) sets how often the advertised tools are
re-checked.

## Error codes

As in the contract: `browse_not_running`, `browse_error`, `needs_human`,
`timeout`, `bad_args`, `too_large`, `unsupported`, `bad_recipe`,
`recipe_changed`, `not_approved`, `user_denied` (the last two with status
`denied`).
