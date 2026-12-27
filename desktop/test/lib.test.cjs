// node --test: the shell's pure logic (no Electron needed).
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const settings = require("../lib/settings.cjs");
const autostart = require("../lib/autostart.cjs");
const { trayView, notifications } = require("../lib/state.cjs");

test("settings merge keeps nested defaults and drops unknown keys", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "pawn-desk-"));
  fs.writeFileSync(path.join(dir, "settings.json"), JSON.stringify({ hotkeys: { toggleHud: "Ctrl+Alt+H" }, evil: 1 }));
  const s = settings.load(dir);
  assert.equal(s.hotkeys.toggleHud, "Ctrl+Alt+H");
  assert.equal(s.hotkeys.toggleRecording, settings.DEFAULTS.hotkeys.toggleRecording);
  assert.equal(s.evil, undefined);
  settings.save(dir, settings.merge(s, { autostart: true }));
  assert.equal(settings.load(dir).autostart, true);
});

test("broken settings file falls back to defaults", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "pawn-desk-"));
  fs.writeFileSync(path.join(dir, "settings.json"), "{nope");
  assert.deepEqual(settings.load(dir), settings.DEFAULTS);
});

test("autostart entry is written and removed", () => {
  const file = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "pawn-auto-")), "autostart", "pawn-desktop.desktop");
  autostart.set(true, '"/opt/PAWN.AppImage"', file);
  const text = fs.readFileSync(file, "utf8");
  assert.match(text, /^Exec="\/opt\/PAWN.AppImage" --minimized$/m);
  autostart.set(false, "", file);
  assert.equal(fs.existsSync(file), false);
});

test("tray view follows state, pause and recording", () => {
  assert.equal(trayView(null, null).icon, "offline");
  assert.equal(trayView({ state: "IDLE" }, { recording: false }).icon, "idle");
  assert.equal(trayView({ state: "THINK" }, { recording: true, elapsed_sec: 61 }).icon, "think-rec");
  const paused = trayView({ state: "IDLE", wake_paused: true }, { reachable: false });
  assert.equal(paused.icon, "paused");
  assert.match(paused.tooltip, /wake paused · recorder offline/);
  assert.match(trayView({ state: "IDLE" }, { recording: true, elapsed_sec: 3725 }).tooltip, /recording 01:02:05/);
});

test("notifications: stop, upload failure, fault, offline", () => {
  const rec = (recording, failed = 0, elapsed = 90) => ({
    reachable: true,
    recording,
    elapsed_sec: elapsed,
    chunks: Array.from({ length: 3 }, (_, i) => ({ index: i + 1, status: i < failed ? "upload_failed" : "uploaded" })),
  });
  const h = (state = "IDLE") => ({ state });
  assert.deepEqual(notifications(null, { health: h(), recorder: rec(true) }), []);
  assert.deepEqual(notifications({ health: h(), recorder: rec(true) }, { health: h(), recorder: rec(true) }), []);
  assert.equal(notifications({ health: h(), recorder: rec(true, 0) }, { health: h(), recorder: rec(true, 1) })[0].title, "Upload waiting");
  const lost = { ...rec(true), source: { ok: false } };
  assert.equal(notifications({ health: h(), recorder: rec(true) }, { health: h(), recorder: lost })[0].title, "Recording: no signal");
  assert.deepEqual(notifications({ health: h(), recorder: lost }, { health: h(), recorder: lost }), []);
  assert.equal(notifications({ health: h(), recorder: rec(true) }, { health: h(), recorder: rec(false) })[0].body, "00:01:30 · 3 chunks");
  assert.equal(notifications({ health: h(), recorder: null }, { health: h("FAULT"), recorder: null })[0].title, "PAWN fault");
  assert.equal(notifications({ health: h(), recorder: null }, { health: null, recorder: null })[0].title, "PAWN offline");
});
