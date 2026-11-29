// The assistant daemon as a systemd --user unit (installed by `make install-services`); it hosts the recorder.
const { execFile } = require("node:child_process");

function systemctl(args) {
  return new Promise((resolve) => {
    execFile("systemctl", ["--user", ...args], { timeout: 15000 }, (err, stdout, stderr) => {
      resolve({ ok: !err, out: String(stdout || "").trim(), err: String(stderr || "").trim() });
    });
  });
}

async function status(units) {
  const out = {};
  for (const [name, unit] of Object.entries(units)) {
    const r = await systemctl(["is-active", unit]);
    out[name] = r.out || (r.ok ? "active" : "unknown");
    if (out[name] === "inactive" || out[name] === "unknown") {
      const exists = await systemctl(["cat", unit]);
      if (!exists.ok) out[name] = "not installed";
    }
  }
  return out;
}

async function act(units, name, action) {
  if (!["start", "stop", "restart"].includes(action)) throw new Error(`bad action ${action}`);
  const unit = units[name];
  if (!unit) throw new Error(`unknown service ${name}`);
  const r = await systemctl([action, unit]);
  if (!r.ok) throw new Error(r.err || `${action} ${unit} failed`);
  return status(units);
}

async function ensureStarted(units) {
  const st = await status(units);
  for (const [name, state] of Object.entries(st)) {
    if (state !== "active" && state !== "not installed") await systemctl(["start", units[name]]);
  }
  return status(units);
}

module.exports = { status, act, ensureStarted };
