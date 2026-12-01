<!-- Copied from pawnai (parakeet) docs/plans/QUICK_DROP.md; the canonical copy lives there. -->

# Plan: Quick drops (voice client spec)

Status: server done, clients pending, 2026-11-29. A **drop** is one short text
saved at once as a vault note (`Pawn/Drops/{date}/{HHMMSS} {slug}.md`) plus a
timeline row. The portal shows drops on the Drops tab; a background model then
proposes a thread for each one. This page is for the assistant clients
(`pawnai-assistant`, `pawnai-assistant-android`); copy it into their repos.

## What the user says

| language | utterance | intent |
|---|---|---|
| it | "nota: chiama Anna per il preventivo" | `note.drop` |
| it | "nota, comprare il latte" | `note.drop` |
| en | "note: call Anna about the quote" | `note.drop` |
| en | "drop: ask for three quotes" | `note.drop` |
| it | "note che cosa hai detto" | no match (no colon or comma) |

The shared fixtures are in `contracts/utterances/shared.fixtures` (synced by
`scripts/sync-contracts.sh`). Slots: `text` is everything after the prefix and
its colon or comma, unchanged. Prefixes: `nota`, `note`, `drop`, `appunta`,
`annota`, `segna`. A leading `!task` in the text also extracts tasks and
decisions; the server strips it.

## Path A: local intent (preferred)

Match `note.drop` locally, then:

```
POST /v1/assistants/drops
Authorization: Bearer <device token>
{"text": "chiama Anna per il preventivo", "device_id": "<id>", "lang": "it"}
```

- `201 {"receipt": {"id", "note_key", "status", "duplicate"}, "speak": "Annotato."}`
- Say `speak`. It is `Already noted.` / `Già annotato.` when the same text was
  dropped in the last two minutes (nothing is written twice).
- `422`: empty text. `401`: bad device token. `503`: the server has no vault;
  say a short failure line.
- Works in locked access: no unlock needed, no model turn, no tools.

## Path B: via the voice turn (fallback)

When the client has no local intent match (for example the wake word fired and
the whole phrase goes to the server), send it as a normal turn. The server
spots the prefix before any model runs:

```
event: answer
data: {"content": "Annotato.", "access": "chat", "controls": []}

event: done
data: {"conversation": "voice:…", "run_id": null, "access": "chat"}
```

Replay `contracts/voice/drop.sse` in the client's unit test (it is listed in
`contracts/voice/cases.json`). No `display`, no `end` control: the
conversation stays open if it was open.

## Client checklist

1. Add the `note.drop` rule to the local grammar (it and en), with the fixtures
   above as test cases. Linux alias: `note.drop = note.drop`.
2. Call `POST /v1/assistants/drops` and speak `speak`.
3. Offline: queue `{text, captured_at}` on the device and post when the
   network returns. The server stamps the drop with its own receive time, so
   keep the order and flush slowly; a later `captured_at` field is a possible
   server change, not done yet.
4. Show the text on screen if the client has one (the user may want to check
   what was heard).
5. Keep wake-word turns and drops separate in the voice thread: a drop does not
   create or extend a conversation.

## Server pieces (for reference)

- `pawn_agent/tools/drops_impl.py`: `ingest_drop`, `parse_voice_drop`, `drop_ack`.
- `pawn_server/core/assistants_api.py`: `POST /v1/assistants/drops`.
- `pawn_server/core/api_server.py`: the prefix check at the top of `/v1/pawn/voice`.
- `pawn_server/core/drops.py`: timeline, nesting proposals, the worker loop.
- Agent tool `note_drop` (full access) and chat command `/drop` / `/note`.
