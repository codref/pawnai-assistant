// Tray state from /health + /api/recorder/status, and the notifications a change deserves.

const ICON_FOR = {
  IDLE: "idle",
  STIR: "stir",
  AWAKE: "awake",
  LISTEN: "awake",
  HOLD: "awake",
  BUSY: "think",
  THINK: "think",
  SPEAK: "speak",
  FAULT: "fault",
};

function trayView(health, recorder) {
  if (!health) return { icon: "offline", tooltip: "PAWN — offline", state: "OFFLINE", recording: false, paused: false };
  const state = String(health.state || "IDLE");
  const paused = !!health.wake_paused;
  const recording = !!(recorder && recorder.recording);
  let icon = paused && state === "IDLE" ? "paused" : ICON_FOR[state] || "idle";
  if (recording) icon += "-rec";
  const parts = [`PAWN — ${paused && state === "IDLE" ? "wake paused" : state.toLowerCase()}`];
  if (recording) parts.push(`recording ${clock(recorder.elapsed_sec || 0)}`);
  else if (recorder && recorder.reachable === false && !recorder.disabled) parts.push("recorder offline");
  return { icon, tooltip: parts.join(" · "), state, recording, paused };
}

function clock(sec) {
  const s = Math.max(0, Math.floor(sec));
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(Math.floor(s / 3600))}:${pad(Math.floor((s % 3600) / 60))}:${pad(s % 60)}`;
}

function failedCount(recorder) {
  return ((recorder && recorder.chunks) || []).filter((c) => c.status === "upload_failed").length;
}

/** Notifications between two polls: [{title, body}]. */
function notifications(prev, cur) {
  const out = [];
  if (!prev) return out;
  if (prev.health && !cur.health) out.push({ title: "PAWN offline", body: "The assistant service stopped answering." });
  const was = prev.recorder || {};
  const now = cur.recorder || {};
  if (was.recording && now.recording === false && now.reachable !== false) {
    out.push({ title: "Recording stopped", body: `${clock(was.elapsed_sec || 0)} · ${(was.chunks || []).length} chunks` });
  }
  if (now.recording && failedCount(now) > failedCount(was)) {
    out.push({ title: "Upload failed", body: `${failedCount(now)} chunk(s) of this take failed to upload` });
  }
  const s0 = prev.health && prev.health.state;
  const s1 = cur.health && cur.health.state;
  if (s1 === "FAULT" && s0 !== "FAULT") out.push({ title: "PAWN fault", body: "Check the HUD log." });
  return out;
}

module.exports = { trayView, notifications, clock };
