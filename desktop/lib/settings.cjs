// Desktop app settings: <userData>/settings.json, merged over defaults.
const fs = require("node:fs");
const path = require("node:path");

const DEFAULTS = Object.freeze({
  hudUrl: "http://127.0.0.1:8787",
  autostart: false,
  startMinimized: false,
  pillOnStart: false,
  closeToTray: true,
  notifications: true,
  manageServices: false,
  // Off by default: the HUD barely animates, and without it the shell uses ~60 MB less
  // (measured: tray ~240 MB vs ~300 MB PSS). Applied at the next start.
  hardwareAcceleration: false,
  // One service: the assistant hosts the recorder in-process.
  units: { assistant: "pawn-assistant.service" },
  hotkeys: { toggleHud: "Super+Alt+P", toggleRecording: "Super+Alt+R", pauseWake: "Super+Alt+W" },
  pillBounds: null,
});

function merge(base, patch) {
  const out = { ...base };
  for (const [k, v] of Object.entries(patch || {})) {
    if (!(k in DEFAULTS)) continue; // unknown keys are dropped
    if (v && typeof v === "object" && !Array.isArray(v) && DEFAULTS[k] && typeof DEFAULTS[k] === "object") {
      out[k] = { ...base[k], ...v };
      // Fixed-shape maps: keys no longer in DEFAULTS (e.g. the old units.recorder) are dropped.
      if (k === "units") for (const u of Object.keys(out[k])) if (!(u in DEFAULTS[k])) delete out[k][u];
    } else {
      out[k] = v;
    }
  }
  return out;
}

function load(dir) {
  const file = path.join(dir, "settings.json");
  try {
    return merge(structuredClone(DEFAULTS), JSON.parse(fs.readFileSync(file, "utf8")));
  } catch {
    return structuredClone(DEFAULTS);
  }
}

function save(dir, settings) {
  fs.mkdirSync(dir, { recursive: true });
  const file = path.join(dir, "settings.json");
  const tmp = `${file}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(settings, null, 2));
  fs.renameSync(tmp, file);
}

module.exports = { DEFAULTS, merge, load, save };
