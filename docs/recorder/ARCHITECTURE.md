"""Documentation for PawnAI Recorder."""

## A take, from source to server

```
PulseSource (capture.py) → TakeWriter (writer.py) → Outbox (outbox.py) → S3 + PawnQueue
      parec, watchdog         .parts/ → chunk files      .outbox/, one worker, retries
                                    └→ taps (level meter, live insights)
```

- **Capture** reads the source and nothing else. No data for a few seconds, or `parec` ending, is a lost source: the take stays open, capture reconnects with a growing delay, and the gap is recorded (snapshot `source`, and a note in the session).
- **Writer** puts the open chunk on disk as audio arrives, so a crash loses at most the last moments. `recover()` finishes chunks left in `.parts/` at the next start. A chunk gets its index when it opens.
- **Outbox** keeps every upload and job on disk until it is done. The job that closes a session goes out last, after its chunks, in index order. It resumes after a restart. Ambient recordings use it too.
- `RecordingSession` ties them together: `idle → starting → recording → stopping`. Stop returns when the last chunk is on disk; delivery goes on in the background (snapshot `delivery`).
- `add_tap(fn)` gets each block of a take on the writer thread and must return at once.

## Ambient recording

`pawnai_recorder/core/ambient.py` (`recorder.ambient` in PAWN's YAML; embedded mode only).

- `AmbientMonitor` reads one PulseAudio source with `parec` (16 kHz mono, 40 ms frames) and runs Silero VAD (openWakeWord bundle; energy gate fallback).
- `Segmenter` (pure, frame-clocked) opens a *candidate* after `open_speech_s` of speech within `open_window_s` (plus `pre_roll_s`), closes it after `close_gap_s` of silence or `max_duration_s`, and fires one check after `check_after_s` of speech.
- The check is injected by PAWN (`pawn_assistant/commands/builtin/recorder/ambient_check.py`): edge ASR (local Whisper fallback) over the first minutes, then one `/edge/intent` call with a JSON schema (phrase model fallback) → `{coherent, title, slug, reason}`.
- Coherent → `promoted` as `amb-<yymmdd-HHMM>-<slug>`. Audio stays local until the candidate closes, so rename / discard are free; on close the chunks are uploaded and one `transcribe-diarize` is published with `kind: ambient`, `chain_agent: false` (diarization only). The take is mirrored into `recordings.jsonl` with `kind: ambient`.
- Not coherent / no verdict → `rejected` / `undecided`, kept in `<output_dir>/ambient/` (one `<id>.json` sidecar + `<id>_NN.flac`), promotable by hand, purged after `retention_days`.
- A manual take closes the open candidate and pauses ambient; a PAWN voice turn only drops its frames (no split).
- Control: `GET /ambient`, `POST /ambient/{enable|disable}`, `POST /ambient/candidates/{id}/{promote|discard|rename}`; the session snapshot carries `ambient`, which the HUD relay turns into `ambient_*` events and the `ambient` widget.
