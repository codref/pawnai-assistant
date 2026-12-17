# Plan: talking to pawn at length, reliably

Status: steps 1–5 implemented 2026-12-14 (step 6, the manual check, pending).
Replaces the patch-by-patch work of the same day.

## What went wrong today (from the debug captures)

| time | what you said | what happened |
|---|---|---|
| 19:45, 19:48 | ~10 s sentences | cut at the 10 s cap; the rest lost while pawn answered |
| 20:21 | "vorrei conversare… stiamo parlando di cyber security…" | cut at 30 s, rest lost |
| 20:28 | "volevo fare una conversazione, ascoltami un pochettino, quindi…" (15 s) | "ascoltami" inside the sentence switched on listen mode; the sentence itself was spent as the trigger |
| 20:28–20:31 | answers to "È tutto?" | not recognised (only short exact answers counted) → asked again; the question stayed open, later "che ore sono" was taken as content |
| 20:48 | "Facciamo una conversazione, vorrei capire che cosa fare in caso di incidenti di cyber security…" (40 s) | captured correctly in two chunks, **then classified as `pawn.start`**: chat opened, "Dimmi.", the 40 s of content discarded |
| 20:49–20:50 | "…rispondi?", "che risponde" | waiting for an answer that was never going to come |

Two root causes, not ten bugs:

1. **Commands are matched inside free speech.** Plugin regexes use `search` on the
   whole transcript, whatever its length. A 3-word command phrase anywhere in a
   40-second monologue wins, and the monologue is replaced by the command's
   canned reply. Verified today: the 20:48 monologue → `pawn.start`;
   "ho messo un timer di cinque minuti ma poi il server si è fermato…" → `timer.set`.
2. **We were blind.** The service logs only to its terminal; every diagnosis today
   was reconstructed from WAV files. Each fix was a guess, and each guess added a
   mode or a rule.

Pieces that do work and stay: background chunking (no audio lost past the cap),
the longer pause tolerance once you are talking, the bonsai model setting.

## Design principles

* **P1 Length decides the role.** A short utterance can be a command. A long one is
  always content for the conversation. A command phrase at the *start* of a long
  utterance ("facciamo una conversazione, vorrei capire…") is an opener: it does its
  job *and* the rest is delivered as content.
* **P2 Nothing you say is silently dropped.** Every transcript ends up either as a
  command, as content sent to pawn, or in a log line saying why not.
* **P3 One conversation mode, one optional listen mode, explicit state.** The
  conversation state machine is written down (below) and every transition is logged.
* **P4 Every turn leaves a record.** If something feels wrong, `pawn-assistant turns`
  shows what was heard, how it was routed and why — no WAV archaeology.

## Changes

### 1. Turn journal (do first)

* `serve` always writes a rotating log file (`~/.local/state/pawn-assistant/serve.log`)
  besides the terminal.
* One JSONL record per turn (`turns.jsonl`, same folder, capped size): time, how it
  started (wake / follow-up / typed), audio length and chunk count, transcript,
  routing decision (`intent`, `source`, and the rule that decided: `short-command`,
  `long-content`, `opener+content`, `floor`, `aside`, `listen-park`…), floor and
  listen state before/after, reply text, latencies (ASR, pawn first token, total).
* `pawn-assistant turns [-n 20]` prints them readably.

### 2. Router gate: long speech is content (root cause 1)

In `CommandRouter.handle`, before any fast-path or intent model:

* Count words of the normalised transcript. `≤ command_max_words` (default 12 —
  8 cut real commands like "fammi partire il conto alla rovescia per la pasta"):
  today's routing, unchanged. Longer: **content**.
* Content goes to the floor holder if there is one, else down the reply chain
  (pawn → local), exactly as an unmatched utterance does today.
* Exceptions, checked first because they are explicit:
  * raw prefixes (`nota: …` quick drops) — a dictated note is long by nature;
  * **openers**: a command declares `openers` = anchored start phrases that take
    content. Pawn: "facciamo/iniziamo una conversazione", "parliamo", "ti racconto
    una cosa", "ascoltami", "let's talk", "let me tell you something". Long
    utterance starting with one → run the opener (open the chat / listen mode) and
    hand the remainder to it as the first content, in the same turn.
* The intent model (LLM) is never asked about long utterances (it was the other
  way a long sentence could be turned into a command).
* Inside a conversation the short-utterance rules stay as they are (asides ≤ 5
  words, exact "stop"). Pawn's own end/lock regexes become anchored and
  short-only, so "quando ho finito la riunione…" can never end the chat.

### 3. Conversation state machine (written down, enforced, logged)

```
            "parliamo" / opener+content / long content
 IDLE ───────────────────────────────────────────────► TALK (hot)
   ▲                                                    │  each turn: pawn answers after
   │ warm window over / "fine conversazione"            │  your pause (1.6 s once talking)
   └──────────────── WARM ◄───── listen_s silence ──────┤
                      │ wake word → TALK                │ "ti racconto una cosa"
                                                        ▼
                                                   LISTEN (parking, no replies)
                                                        │ pause listen_pause_s
                                                        ▼
                                                   ASK "È tutto?" (≤ 10 s)
                       yes… / silence → send buffer → TALK
                       no… / more talk → LISTEN
                       "lascia perdere" → TALK, buffer dropped
```

* Listen state lives only inside TALK/LISTEN/ASK; leaving the conversation, or the
  ASK window ending, always clears it (today's fix, kept and covered by tests).
* State is shown in the HUD chat status at every transition.

### 4. Don't leave the user wondering

* When a long turn is sent, the chat shows it immediately as your bubble and the
  status "pawn sta pensando…" (already exists for normal turns; make sure overflow
  and listen sends use the same path).
* Thinking cue (soft blip every `thinking_cue_s`) also for these sends.
* A failed or empty pawn answer is always said ("Pawn non risponde.") — never silence.

### 5. Tests that replay your sessions

* Scenario tests built from today's real transcripts (table above), driving
  router + pawn plugin + loop with a fake pawn-server: each must end with pawn
  receiving the full text.
* A guard test over every plugin: any sentence of > 8 words made of a command
  phrase plus unrelated content must not run that command (catches the next
  `timer.set`-style grab automatically).

### 6. Manual check (with you, after it lands)

Run `serve` in the app's Terminal panel so the log is readable live, then:

1. "hey pawn, che ore sono" → the time.
2. "hey pawn, facciamo una conversazione, vorrei capire …" for 40+ s → pawn answers
   *the content*.
3. In the conversation, talk 60 s with pauses of 1 s → one answer at the end.
4. "ti racconto una cosa" → talk with 3 s pauses → "È tutto?" → "sì, cosa ne pensi?"
   → answer to everything.
5. "che ore sono" afterwards → the time.

`pawn-assistant turns` after each step must show the routing you expected.

## Not in this plan

* Listening while pawn speaks (needs echo cancellation, `aec.enabled` is off).
* Think-loud (step 3 of the earlier proposal) — after this is solid.
* ASR quality: today's local re-transcriptions were rough, but the live engine is
  parakeet on pawn-server; the turn journal will show whether its text is the problem.

## Order

1 → 2 → 5 (scenario + guard tests) → 3/4 (mostly verifying and logging what exists)
→ 6 with you. Steps 1 and 2 are the bulk; nothing here adds a new mode.

## As built

* `pipeline/journal.py` — `TurnJournal`, fed by `WakeLoop._emit_event`, closed in
  `_after_turn`; `serve.log` + `turns.jsonl` in `~/.local/state/pawn-assistant/`;
  `pawn-assistant turns [-n N] [--full] [-f]`. Config: `server.log_file`,
  `server.turn_journal`.
* `CommandRouter._handle_long` — the gate; every `CommandResult` carries `rule`.
  Config: `brain.command_max_words` (0 = off).
* `Command.opener(norm, text)` / `CommandRegistry.opener` — pawn: "ti racconto…"
  → `pawn.listen` (content = first parked piece), "facciamo una conversazione…"
  → `pawn.start` (content sent to pawn). The *whole* utterance is the content.
* Pawn's start/end/lock regexes anchored; answers to "È tutto?" of any length
  handled in `converse` (`_asking_answer`).
* Long overflow turns go through `_run_command` like any utterance.
* Non-phrased replies are spoken sentence by sentence (first audio sooner).
* Tests: `tests/test_long_speech.py` (scenarios + guard over every plugin
  phrase), `tests/test_journal.py`.

## As built (2), 2026-12-17: endpointing on real mics

Long phrases still failed. This time the cause came from the recordings
themselves (`pawn-assistant replay`, below), not from guesses. **On a quiet
mic Silero under-counts speech.** The laptop's internal mic peaks at about
0.04, and Silero scores most of that voice at 0.2–0.45, under the 0.45 bar.
Soft speech then counted as silence, so turns were cut mid-phrase. Worse, a
turn with less than `min_speech_ms` of *counted* speech could never end on a
pause. It held the mic until the 30 s cap: 27 s on one follow-up, 20 s on a
"che ore sono" on the Jabra.

Rules now (`pipeline/loop.py`, `pipeline/level.py`):

* **Level normalisation for the VAD** (`vad.normalize`, cap
  `vad.normalize_max_gain_db` 24). The voice level is learned from the wake
  word (second-loudest frame of the last ~1.3 s), then from latched speech.
  Gain is never below 1×. Silence and room noise do not set it. ASR input is
  peak-normalised too (`asr.normalize`). On the 17 Dec laptop capture, the
  voice the VAD hears goes from 3.2 s to 6.9 s.
* **Hysteresis**: a turn starts at `vad.threshold` (0.45) and stays speech
  down to `vad.neg_threshold` (0.25).
* **A latched turn always ends on the pause.** Under `min_speech_ms` of voice
  *and* of loud frames (≥ `energy_speech_db`), it is a blip: the mic
  un-latches and keeps listening, and the audio is kept. If the listen window
  ends with only blips, the window goes to ASR and is judged like a
  follow-up, so noise words are dropped. It no longer waits for the cap.
* **Every close is logged**: `turn end: silence|cap|window after N s (voice,
  loud, vad gain)` in `serve.log`, and `mic: closed on …` in `pawn-assistant
  turns`.
* **Replay**: `pawn-assistant replay debug-audio/<x>_utt.wav --wake
  debug-audio/<y>_wake_*.wav [--floor] [--followup --listen-s N]` shows where
  the mic closes and why, using the real VAD. The captures behind these rules
  are tests (`tests/fixtures/audio`, `tests/test_endpoint_replay.py`).

Still open: a pause longer than `silence_end_long_ms` (1.6 s) ends a turn. On
17 Dec a reminder list was continued after a ~4 s pause. A pause that long is
a new turn by design. The dictation window that tried to bridge it was
removed: it added a beep and a wait to every note.
