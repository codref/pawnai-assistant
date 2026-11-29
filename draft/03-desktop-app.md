# Point 6 — PAWN desktop app (Vue 3 + Quasar HUD, settings, recorder, Electron shell)

Replace the Phaser HUD with a light Vue 3 + Quasar app in the same cyberpunk style, give both
daemons (assistant and recorder) a settings UI, show recorder activity in the HUD, and wrap it
all in a thin Electron tray app for Linux.

Status: **plan**, nothing implemented. Phase 0 must confirm the CPU diagnosis before Phase 2.

## Goals

1. **Idle means idle.** In `IDLE` with the window visible, the page draws nothing: no animation
   loop running and no infinite animations. With the window hidden or in the tray, zero renderer
   work.
2. **Every assistant action keeps its cyberpunk feedback** (state colours, rings, glyph, glitch,
   flashes), now drawn with SVG/CSS instead of WebGL.
3. **Recording is a first-class skill** with its own visual feedback, voice intents and
   controls.
4. **Both daemons are configurable from the UI**, without hand-editing YAML and without losing
   the comments in the YAML files.
5. **A Linux desktop app** (tray, hotkeys, autostart) that adds nothing to the Python
   processes; a plain browser on `127.0.0.1` keeps working.

## Why the current HUD is heavy (to confirm in Phase 0)

| Source | Where | Cost |
|---|---|---|
| Phaser WebGL loop, 30 fps forever | `static/js/presence.js` `update()` clears and redraws the rings every frame; IDLE still runs a sine pulse and an endless glyph tween | GPU + renderer at 30 Hz |
| Full-screen `.scanlines` overlay (fixed, z-index 40) over a repainting canvas | `static/css/hud.css` | the whole screen is recombined every frame |
| Meter at 20 Hz in every state, ~20 fields | `pipeline/loop.py` `_emit_meter`, `hud.meter_hz: 20` | ~20 text updates + bar + sparkline + Phaser per message; `_rss_mb()` reads `/proc` 20×/s |
| Infinite CSS animations | `wm-sweep` (5 s, every window), `pulse`, radio `rd-eq` / `rd-marquee`, `drop-shadow` filters | constant repaints |
| Timer widget | `timer/widget.js` `setInterval(tick, 250)` | 4 wakeups/s per timer |

## Architecture

```
┌──────────────── Electron shell (desktop/) ────────────────┐
│ tray · hotkeys · single instance · notifications ·        │
│ window = BrowserWindow → http://127.0.0.1:<hud port>/     │
└───────────────┬───────────────────────────────────────────┘
                │ HTTP + WS  (same origin, Origin-checked)
┌───────────────▼──────────── pawn-assistant serve ─────────┐
│ FastAPI: /ws · /api/settings/* · /api/recorder/* (proxy)  │
│ serves ui/ build from pawn_assistant/static/dist          │
│ recorder command plugin: RecorderClient + event relay     │
└───────────────┬───────────────────────────────────────────┘
                │ HTTP (Bearer token, server-side only) + SSE /events
┌───────────────▼──────────── pawnai-recorder serve :8765 ──┐
│ sessions · chunks · S3 upload · PawnQueue jobs · /config  │
└───────────────────────────────────────────────────────────┘
```

- **The assistant backend is the only server the UI talks to.** It calls the recorder on the
  UI's behalf, so the recorder token never reaches the browser, and voice intents and HUD
  buttons share one `RecorderClient`.
- **Two separate processes, two venvs, two systemd user units.** No Python merge: the assistant
  is pinned to 3.11 (`tflite-runtime`), the recorder uses pyaudio, and their lifecycles differ.
- **Audio routing:** the recorder captures the **raw** mic source, never the echo-cancel source
  the assistant may use with `aec.enabled`.
- **Where the code lives:** `ui/` (Vite project) and `desktop/` (Electron) sit in this repo,
  because this repo is the backend the UI talks to. The recorder only gets API additions.

## UI shell (Vue 3 + Quasar)

**Stack:** copy the portal's setup: Vite 8, `@quasar/vite-plugin`, Pinia, vue-router,
vue-tsc, vitest. The build outputs to `pawn_assistant/static/dist` and ships inside the wheel,
so a user without Node still gets the UI. The Makefile builds `ui` before `uv build`.

**Theme:** port the `hud.css` tokens (`#05080c` background, cyan `#3de7ff`, amber `#ffb020`,
violet `#c77dff`, green `#7dffb0`, magenta `#ff3d6e`, Orbitron/mono) to Quasar brand SCSS
variables and `--pawn-*` CSS variables. Dark mode only. The scanlines become a **static**
overlay on the mast only, not a full-screen layer over moving content.

**Routes / layout**
- `/` **HUD**: mast (brand, state chip, REC chip, modules, settings) · presence orb ·
  window layer + tray · transcript/event log.
- **Diagnostics drawer** (right `q-drawer`, closed by default): the current signal / wake /
  utterance / command panels and the sparkline. Opening it asks for the fast meter.
- `/settings`: Assistant · Recorder · Desktop tabs (see below).
- `/recorder`: sessions list, current session, notes, screenshots.

**State (Pinia)**
- `telemetry` uses `shallowRef`, and meter messages are applied once per animation frame.
- Other stores: `transcript` (capped at 40 lines), `windows`, `commands`, `gain`, `recorder`,
  `settings`.
- Each store matches one WS message type. TypeScript types are generated from pydantic (see
  Protocol).

**Window manager:** reuse the portal's `FloatWindow.vue` in place of `wm.js` (drag,
minimize-to-tray, anchors). Keep the steps-based glitch-in/out entry and exit animations; drop
the endless `wm-sweep`, or run it once on open.

**Plugin widgets**
- `WidgetHost.vue` keeps the existing `PawnWidgets.register(kind, { mount(body, data, api) })`
  contract and loads `hello.assets` as today, so entry-point plugins work unchanged.
- The built-in timer, radio and pawn widgets become SFCs in `ui/src/widgets/`, registered by
  `kind`. The vanilla path stays for third-party plugins.
- Timer: one shared 1 Hz ticker for all timers, paused when `document.hidden`.

## Visual feedback (cyberpunk, compositor-only)

**Rules**
- Animate only `transform` and `opacity`.
- One CSS variable `--level` (0..1) on the orb, updated at most once per frame.
- `IDLE` is completely static.
- Every animation pauses on `document.hidden` (via `html[data-hidden]`) and respects
  `prefers-reduced-motion`.
- Any animation that loops is either a `steps()` blink at ≤ 2 Hz or runs only in a non-idle
  state.

### Assistant states (keep all current behaviour)

| State / event | Orb (SVG) | Elsewhere |
|---|---|---|
| `IDLE` | dim teal ring + core, glyph at 55 % — **no animation** | chip `IDLE` |
| `STIR` | ring opacity and scale follow `wake_score`, amber | sparkline crosses threshold line |
| beep / `AWAKE` | 280 ms white-cyan flash + ring burst (one-shot) | chip flashes |
| `LISTEN` / `HOLD` | third ring follows `--level` (mic RMS) | partial transcript line with `…` |
| `BUSY` / `THINK` | glyph rotates (only in these states), amber / violet | intent line `→ intent · via · ms` |
| `SPEAK` | green wave ring | reply line `PAWN: …` streams in |
| barge-in | RGB-split glitch, 200 ms | `✂ cut off (wake 0.xx)` |
| `FAULT` | magenta core, steps glitch, 2 Hz | `FAULT:` log line + toast |
| window open/close | steps(7) glitch-in, steps(4) RGB shift (as today) | — |

### Recording skill (new)

Recorder state is a **second channel, independent of the assistant state**: you can talk to
PAWN while a session records.

| Recorder event | Orb | Mast / log / tray |
|---|---|---|
| session armed / started | outer **segmented red ring** fades in; `REC` dot blinks with `steps(2)` at 1 Hz | chip `● REC 00:00:00 · ch 01`; log `▶ session <id> · <device>`; tray icon red |
| recording (running) | thin red arc fills over `chunk_size` (120 s), resets on rotate; second level tick shows the recorder's own input level | elapsed updates at 1 Hz from server time (no client timer drift) |
| chunk closed | the arc snaps to a new segment; the old segment turns amber (pending upload) | `▣ chunk 07 closed · 1.9 MB` |
| chunk uploaded | segment turns cyan | `⇪ chunk 07 → s3 · 640 ms` |
| upload failed / retry | segment turns magenta, short glitch | `⚠ chunk 07 upload failed (retry 2)` + toast |
| job queued | violet tick on the segment | `⧗ transcribe-diarize queued` |
| flush | one-shot pulse inward | `⇥ flushed chunk 08` |
| note added | — | `✎ note: …` |
| screenshot | 120 ms full-frame white flash + scanline sweep (one-shot) | `⌗ screenshot DP-1` + thumbnail in session window |
| stopped | ring collapses (steps out) and fades | `■ session <id> · 00:42:10 · 21 chunks` + notification |
| recorder offline | ring hidden, chip `REC ⨯` grey | Recorder tab shows "service not reachable" with a start button |

The same feedback appears whether the action came from a voice intent, a HUD button, the tray
or the hotkey: every path goes through the recorder's `/events` stream.

## Settings UI

### Ownership and transport

Each daemon owns its config file and the endpoints that read and write it. The UI never writes
files directly.

| | Assistant | Recorder |
|---|---|---|
| File | `discover_config_path()` (`./pawn-assistant.yaml` or `~/.config/pawn-assistant/config.yaml`) + `~/.local/state/pawn-assistant/commands.json` | `--config` (`~/.config/pawnai-recorder/config.yml`) |
| New endpoints | `GET /api/settings/assistant/schema`, `GET /api/settings/assistant`, `POST …/validate`, `PATCH /api/settings/assistant` | `GET /config/schema`, `GET /config`, `POST /config/validate`, `PATCH /config` (Bearer) |
| UI path | direct | proxied by the assistant at `/api/settings/recorder/*` |

### Schema-driven forms

- **Each daemon describes its YAML sections with pydantic models.** Assistant: server, audio,
  wake, vad, asr, intent, tts, phrase, commands.*, aec, barge_in, beep, hud, debug. Recorder:
  recording, s3, queue, log, api, desktop.
- **The models export a JSON schema with `x-pawn` UI hints:** `group`, `order`, `widget`,
  `unit`, `min`/`max`/`step`, `secret`, `apply`, `help` (taken from the YAML comments).
- The assistant's `Settings` dataclass and the `_flatten_yaml` mapping stay as the runtime view.
  The pydantic models are the edit view and are checked against `Settings` in a test.
- **The UI renders generic Quasar fields** (toggle, number + slider, select, text, path,
  key/value list) from the schema, so new config keys need no UI code.
- **Custom widgets** where a plain field is not enough:
  - **audio device**: picker from `/devices` (both daemons), with a live level preview
    (the assistant's `probe`/`monitor` logic behind an endpoint).
  - **wake threshold**: slider drawn over a live wake-score sparkline, with near-miss markers.
  - **voice**: Piper catalogue list (`voices.load_catalog`), "test" button (speaks a sample),
    speed/volume/speaker.
  - **gain**: the existing knob (ALSA or software).
  - **commands**: the current modules toggles plus per-command options (radio presets, default
    station, volumes; pawn-server URL/token; keypad lockout).
  - **S3**: endpoint/bucket/prefix + a "test connection" button (reuses the bucket check from
    the recorder's `status`).
  - **queue**: enabled, topic, job toggles + "test publish".

### Saving

- **Validate before writing:** `POST …/validate` returns field errors; the form shows them
  inline.
- **Diff preview:** "N changes" lists `key: old → new` before saving.
- **Writes keep comments and layout.** Switch both daemons from `update_yaml_section`
  (scalars, one level) to a `ruamel.yaml` round-trip writer for nested keys and lists. Keep the
  existing unit tests and add round-trip tests on the example files.
- **Backup and revert:** write `config.yaml.bak` before each save; "Revert last save" restores
  it.
- **Atomic write:** temp file + `rename`.

### Apply semantics (`x-pawn.apply`)

| Level | Meaning | Examples |
|---|---|---|
| `live` | applied immediately, no restart | wake threshold, gain, beep volume, meter rate, command toggles, radio volume, barge-in score |
| `reload` | the daemon restarts its pipeline in-process (loop stop/start, models reloaded lazily) | audio device, VAD timings, ASR engine/language, TTS voice, AEC |
| `restart` | restart the service (systemd unit); the UI offers a button | server host/port, debug dirs |
| `next_session` (recorder) | stored now, used by the next session; **locked while recording** | rate, chunk_size, file_extension, output_dir, S3, queue |

After a save, the HUD shows a one-shot glitch and a toast: `PATCH APPLIED · 3 live · 1 needs
reload`, with a **Reload** / **Restart** action when needed.

### Secrets

- S3 `access_key`/`secret_key`, recorder `api.token`, the pawn-server token and
  `device_token` are **write-only**. GET returns `{"set": true}`, never the value.
- The form shows `●●●● set` with **Replace** and **Clear**.
- The recorder token for the proxy is read from the recorder config path (or a
  `recorder.token` key in the assistant YAML), never sent to the UI.

### Desktop tab (Electron only)

Autostart, start minimized, global hotkeys (record toggle, pause wake word, show HUD), tray
behaviour, notifications on/off. Stored in Electron's `userData/settings.json`, not in either
daemon.

## Protocol changes (assistant WS)

- **Adaptive meter.** `{"type":"subscribe","meter":"fast"|"slow"}` from the client. Default
  `slow` = 2 Hz in `IDLE`. The server sends 20 Hz when the state is not `IDLE` or when any
  client asked for `fast` (diagnostics drawer open).
- **Split meter.** `meter` keeps the fast fields (`rms_db`, `peak_db`, `wake_score`,
  `vad_prob`, `silence_ms`, `state`, `since_ms`). A new `status` message carries the slow
  fields (`device_name`, `sample_rate`, `stream_rate`, `rss_mb`, `overruns`, `queue_depth`,
  residency flags) and is sent only on change, at most 1 Hz. Cache `_rss_mb()` for 1 s.
- **New messages.** `{"type":"recorder", "op":"status"|"event", …}` relays recorder events;
  `{"type":"settings_applied", "daemon", "live":[], "reload":[], "restart":[]}`.
- **Hello.** Add `protocol: 2`, `recorder: {reachable, status}` and the client's subscription
  defaults. The old HUD speaks v1 until it is removed.
- **Types.** Pydantic models in `server/protocol.py` → JSON schema → `json-schema-to-typescript`
  → `ui/src/api/protocol.gen.ts`, checked in CI (`make ui-types` + diff).
- **Security.**
  - Check `Origin` on `/ws` and on the state-changing `/api/*` routes: allow `127.0.0.1` /
    `localhost` on the HUD port and the Electron origin; reject everything else.
  - Today any page open in the browser can connect and toggle commands.

## Recorder changes (pawnai-recorder)

1. **`GET /events` (Server-Sent Events).** On `ThreadingHTTPServer`, one thread per subscriber,
   with a 15 s keep-alive comment. Events: `session_started`, `session_stopped`,
   `chunk_closed`, `chunk_uploaded`, `upload_failed`, `job_published`, `flushed`,
   `note_added`, `screenshot_taken`, `level` (2 Hz, only while recording), `config_changed`.
   Emitted from `core/session.py` (start/stop/rotate), `s3_upload.py`, `queue_producer.py`.
2. **`/config` endpoints** as above, plus the pydantic schema for `AppConfig` sections and the
   `ruamel.yaml` writer; `next_session` fields are refused with 409 while recording.
3. **`desktop.tray: false`** (or `--no-tray`) so the Electron tray replaces the recorder's
   StatusNotifierItem; the default stays `true` when the recorder runs on its own.
4. **`/status`** adds `elapsed_s`, `chunk_index`, `chunk_elapsed_s`, `chunk_size_s`,
   `pending_uploads` so a reconnecting UI can redraw the ring without replaying events.

## Assistant changes (pawnai-assistant)

1. **`recorder` command plugin** (`commands/builtin/recorder/`), which is roadmap point 3:
   - **`RecorderClient`:** httpx, base URL + token from config, timeouts.
   - **Intents:** `recording.start|stop|flush|note|screenshot|status`, with fast-path phrases
     ("inizia/avvia la registrazione", "ferma la registrazione", "aggiungi una nota …",
     "fai uno screenshot", "stai registrando?") + LLM fallback.
   - **Event relay:** an SSE subscriber thread pushes `recorder` WS messages and reconnects
     with backoff; it marks the recorder offline after 3 failures.
   - **Window:** a `recorder` widget kind (session window: elapsed, chunks, uploads, notes
     field, screenshot thumbnails).
2. **`/api/recorder/*` proxy** (start/stop/flush/notes/screenshot/status/sessions/devices), so
   HUD buttons and voice intents share one code path.
3. **`/api/settings/*`** + pydantic config models + `ruamel.yaml` writer + in-process
   `reload` (WakeLoop stop/start with new settings).
4. **Adaptive meter, split `status`, Origin check, protocol v2** (see Protocol).
5. **`packaging/pawn-assistant.service`** (systemd user unit, like the recorder's).

## Electron shell (`desktop/`)

- **Main process only, no bundled UI.** `BrowserWindow.loadURL("http://127.0.0.1:<port>/")`,
  so the UI always matches the running backend. Before the backend is up, show a local "PAWN
  OFFLINE" page with Start buttons.
- **Tray**
  - Icon colour follows the assistant state, with a red dot while recording.
  - Menu: Show HUD · Start/Stop recording · Add note… · Pause wake word · Settings ·
    Restart assistant/recorder · Quit.
- **Window behaviour**
  - Single-instance lock.
  - Closing the window hides it to the tray and **destroys the window** (renderer freed);
    reopening recreates it. `backgroundThrottling: true`.
  - Optional compact "pill" mode: small frameless always-on-top window with the orb + chip
    only.
- **Hotkeys:** `globalShortcut` from the Desktop settings. On Wayland, global shortcuts depend
  on the compositor; fall back to the `xdg-desktop-portal` GlobalShortcuts portal, or document
  binding a compositor shortcut to `pawn-desktop --toggle-recording` (forwarded through the
  single-instance lock).
- **Daemons:** start, stop and restart them through `systemctl --user` (units shipped in both
  repos); the shell never spawns Python itself. Health checks go to `/health` on both.
- **Notifications:** session stopped, upload failure, FAULT, timers/alerts while the window is
  hidden.
- **Security:** `contextIsolation`, `sandbox`, no `nodeIntegration`. The preload exposes only
  `pawnDesktop.{notify, hide, setPill, getDesktopSettings, setDesktopSettings}`. Navigation is
  locked to the backend origin.
- **Packaging:** electron-builder → AppImage + pacman target; optionally a PKGBUILD that also
  installs both units.
- **Memory budget:** about 40–60 MB with the window hidden (main process only), 100–150 MB with
  it open. If that is too much, Tauri 2 is the alternative (WebKitGTK; check its rendering
  quirks first). The UI does not change either way.

## Phases

0. **Measure (half a day)**
   - Measure idle CPU per process with `pidstat -u -p <renderer>,<gpu>,<python> 5`: HUD
     visible, hidden, and closed. DevTools Performance trace, 10 s in IDLE.
   - Repeat with `?nophaser` (skip `mountPresence`), `?noscan`, and `hud.meter_hz: 2`. Record
     the numbers here.
   - **Exit:** the browser-side cost is confirmed (if Python dominates, re-plan).
1. **Protocol + backend**
   - Adaptive meter, split `status`, Origin check, protocol v2, generated TypeScript types.
   - **Exit:** the old HUD still works; idle WS traffic is ≤ 2 msg/s.
2. **Vue HUD at parity**
   - `ui/` scaffold; theme; orb + chip + transcript + diagnostics drawer + modules dialog +
     gain; `FloatWindow` WM; `WidgetHost` (legacy widgets).
   - Served at `/`, old HUD at `/legacy`.
   - **Exit:** every assistant row of the feedback table works; idle renderer CPU ≈ 0 with the
     window visible.
3. **Built-in widgets to SFCs**
   - Timer (shared 1 Hz ticker), radio, pawn keypad.
   - **Exit:** delete `static/js/*`, `static/css/*`, Phaser and `/legacy`.
4. **Settings**
   - Pydantic models + schema + `ruamel` writer + validate/PATCH/backup in both daemons;
     recorder `/config`; assistant proxy; generic form + custom widgets; apply levels; secrets.
   - **Exit:** every key in both example YAMLs can be edited from the UI, and comments survive
     a round trip.
5. **Recording skill**
   - Recorder `/events` + richer `/status` + `desktop.tray`; assistant `recorder` plugin
     (client, relay, intents, widget, proxy); REC chip, orb ring, log lines, `/recorder` route.
   - **Exit:** voice, button and tray each start/stop a session with identical feedback; the
     chunk upload/fail colours are verified against a failing S3 endpoint.
6. **Electron shell**
   - Tray, single instance, hide-destroys-window, pill mode, hotkeys, systemd control,
     notifications, offline page, Desktop settings tab, AppImage + pacman packaging.
   - **Exit:** installs on Manjaro, autostarts, idle with the window hidden ≈ 0 % CPU for the
     shell.

Phases 1–2 deliver most of the CPU saving. Phases 4 and 5 are independent of each other once
Phase 2 lands.

## Tests

- **Backend:** extend `tests/test_ui_bridge.py` / `test_contract.py` for protocol v2 (meter
  gating, `status` on change); settings round trip on `pawn-assistant.example.yaml` and
  `.pawnai-recorder.yml.example` (comments kept, secrets write-only, 409 while recording);
  `RecorderClient` against a fake recorder; SSE relay reconnect.
- **UI:** vitest for stores (frame batching, recorder event → ring segments), schema form
  rendering from a fixture schema, protocol types in sync.
- **Manual / perf:** the Phase 0 measurement script, rerun at the end of Phases 2 and 6.

## Open questions

- Should the pill mode be the default when autostarted, with the full HUD on demand?
- Do recorder settings also need an **offline** editor (recorder stopped), or is "start the
  service to edit" acceptable? The plan assumes the latter.
- Should the shell also manage pawn-server connection settings, or leave them in the
  assistant's `commands.pawn` section (current assumption)?
