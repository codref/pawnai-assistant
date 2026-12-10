# Browse `demonstrate` samples

What Browse's recorder returns (`{startedUrl, steps, summary}`), used by
`pawn_server/core/browser/demonstrate.py` and `tests/test_demonstrate.py`.

These samples are **derived from Browse 0.1.5's recorder source**
(`crates/browse-relay/src/demonstrate.rs`, embedded in the binary): one
`fill` per `input` event (the field's whole value each time), `click` only on
actionable elements with `selector` / `role` / `name`, passwords as
`value: ""` + `redacted: true`, `check`, `select`, navigations. The
navigation step's exact keys (`kind: "navigate"`, `url`) and the `summary`
format are assumed; replace these files with a live capture when one is made
(`pawn-server browser` + the portal Watch me) and keep the tests green.

- `teams-send.json`: open a chat by searching a name, type a message, press
  Enter (the box empties: the converter reads it as `submit`).
- `form-with-login.json`: a sign-in (password redacted), a select, a checkbox,
  a text field and a Submit click.
