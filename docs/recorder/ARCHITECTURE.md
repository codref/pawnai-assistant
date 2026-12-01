"""Documentation for PawnAI Recorder."""

## Ambient recording

`pawnai_recorder/core/ambient.py` (`recorder.ambient` in PAWN's YAML; embedded mode only).

- `AmbientMonitor` reads one PulseAudio source with `parec` (16 kHz mono, 40 ms frames) and runs Silero VAD (openWakeWord bundle; energy gate fallback).
- `Segmenter` (pure, frame-clocked) opens a *candidate* after `open_speech_s` of speech within `open_window_s` (plus `pre_roll_s`), closes it after `close_gap_s` of silence or `max_duration_s`, and fires one check after `check_after_s` of speech.
- The check is injected by PAWN (`pawn_assistant/commands/builtin/recorder/ambient_check.py`): edge ASR (local Whisper fallback) over the first minutes, then one `/edge/intent` call with a JSON schema (phrase model fallback) → `{coherent, title, slug, reason}`.
- Coherent → `promoted` as `amb-<yymmdd-HHMM>-<slug>`. Audio stays local until the candidate closes, so rename / discard are free; on close the chunks are uploaded and one `transcribe-diarize` is published with `kind: ambient`, `chain_agent: false` (diarization only). The take is mirrored into `recordings.jsonl` with `kind: ambient`.
- Not coherent / no verdict → `rejected` / `undecided`, kept in `<output_dir>/ambient/` (one `<id>.json` sidecar + `<id>_NN.flac`), promotable by hand, purged after `retention_days`.
- A manual take closes the open candidate and pauses ambient; a PAWN voice turn only drops its frames (no split).
- Control: `GET /ambient`, `POST /ambient/{enable|disable}`, `POST /ambient/candidates/{id}/{promote|discard|rename}`; the session snapshot carries `ambient`, which the HUD relay turns into `ambient_*` events and the `ambient` widget.
