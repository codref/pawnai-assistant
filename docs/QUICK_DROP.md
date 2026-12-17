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

## Reminders

Status: server done 2026-12-17, clients pending. A drop with a time is also a
reminder: the server fires it when due, so clients need no alarm code.

| language | utterance | intent | when | text |
|---|---|---|---|---|
| it | "ricordami tra due ore di chiamare Anna" | `note.remind` | `tra due ore` | `chiamare Anna` |
| it | "ricordami tra qualche ora che devo chiamare Anna" | `note.remind` | `tra qualche ora` | `devo chiamare Anna` |
| it | "ricordami di chiamare Anna domani alle 9" | `note.remind` | `domani alle 9` | `chiamare Anna` |
| it | "ricordami di comprare il latte" | `note.remind` | `` | `comprare il latte` |
| en | "remind me tomorrow at 9 to send the invoice" | `note.remind` | `tomorrow at 9` | `send the invoice` |
| it | "ricordami tra dieci minuti" | `timer.set` (no body: a local timer) | | |
| it | "ricordami dove ho parcheggiato" | no match (a question) | | |

Openers: `ricordami`, `ricordamelo`, `promemoria`, `remind me`, `set a reminder`.
A reminder needs a body, after `di` / `che` / `to` / `that` or around a time
phrase. The reference parser is `pawn_agent/tools/reminder_time.py`
(`parse_voice_reminder`); clients may match more loosely, since the server
resolves the time.

Local intent: post the body and the raw time phrase.

```
POST /v1/assistants/drops
{"text": "chiamare Anna", "when": "tra due ore", "device_id": "<id>", "lang": "it"}
→ 201 {"receipt": {"id", "note_key", "status", "duplicate", "remind_at"},
       "speak": "Ok, te lo ricordo oggi alle 16:00."}
```

- `when` may be `""`: the server picks a time. `remind_at` (ISO; no offset
  means the server's `coworker.timezone`) sets an exact time instead.
- The server parses explicit times itself ("tra 2 ore", "alle 15:30",
  "domani alle 9", "in 20 minutes"). Vague ones ("tra qualche ora",
  "stasera", none) go to the background model. If that fails, the time is
  guessed (that day 9:00, this evening 19:00, else in 3 hours) and flagged
  `remind_guess` for the portal.
- `speak` says the local time back. The same text and time within two
  minutes is a duplicate: "Promemoria già impostato." / "Already set."
- Voice turn fallback (Path B): "ricordami …" sent as a turn is caught before
  any model run, exactly like drops; see `contracts/voice/remind.sse`.

Delivery: when due, the server sends a `notify` device command (`title`,
`text`) to the assistant that captured it if it is online, else the most
recently active desktop assistant; it shows and speaks it like any `notify`.
If no assistant takes it within 15 s, it goes to ntfy / Matrix.

## Server pieces (for reference)

- `pawn_agent/tools/drops_impl.py`: `ingest_drop`, `parse_voice_drop`, `drop_ack`.
- `pawn_server/core/assistants_api.py`: `POST /v1/assistants/drops`.
- `pawn_server/core/api_server.py`: the prefix check at the top of `/v1/pawn/voice`.
- `pawn_server/core/drops.py`: timeline, nesting proposals, the worker loop.
- Agent tool `note_drop` (full access) and chat command `/drop` / `/note`.
- Reminders: `pawn_agent/tools/reminder_time.py` (parse, resolve, spoken
  confirmation), `drops_impl.ingest_reminder`, and in `drops.py` the
  `reminders` loop (`claim_due`, `deliver_reminder`). Agent tools
  `note_drop --remind-at/--when` and `drops_list`.

## Linux client notes (pawnai-assistant, 2026-12-17)

Not part of the canonical spec above. This is how this client applies it:

- **Tolerant heads.** The local grammar takes the verbs' clitic forms and ASR
  slips: `segnati`, `segnamelo`, `annotami`, `annotta`, `appuntati`;
  `ricordasmi`, `ricorda mi`. These used to fall to the intent model, which
  was slow (26 s once), kept the head in the text, or picked `cancel`.
- **Words over slots.** When the intent model picks `note.drop` /
  `note.remind`, text and time are re-parsed from the utterance, and the
  model's slot is only a fallback with its head stripped.
- **A note with a time is a reminder.** A drop that *ends* with a time phrase
  ("annota di controllare le mail domani"), or *starts* with a clock or
  relative time ("annota alle 9 …"), is posted with `when`. The text stays as
  said. A bare day up front ("prendi nota che domani piove") or a time
  mid-sentence stays a plain note.
- **Read-back.** A drop is confirmed with its text: "Annotato: comprare il
  latte." (≤ 12 words). A reminder uses the server's `speak`.
- **No reminder set.** If `when` was sent but the receipt has no `remind_at`
  (a server without the reminder code), the client says so ("Ma il server
  non ha impostato il promemoria.") and logs a warning.
- Notes are saved at once: no listening window after a note.
