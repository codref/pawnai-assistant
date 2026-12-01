// {"type":"recorder"} → recorder store, log lines, notifications.
// {"type":"settings_applied"} → toast (+ restart hint).
import { Notify } from "quasar";
import type { RecStatus } from "@/stores/recorder";
import { useRecorder, fmtClock } from "@/stores/recorder";
import { useLog } from "@/stores/log";
import { useHudUi } from "@/stores/ui";
import { onServerMessage } from "./hud";

interface RecEvent {
  name: string;
  [k: string]: unknown;
}

function notify(type: "negative" | "positive" | "info" | "warning", message: string, caption?: string) {
  try {
    Notify.create({ type, message, caption, classes: "hud-notify" });
  } catch {
    /* Notify needs the Quasar app (absent in unit tests) */
  }
}

export function onRecorderEvent(ev: RecEvent): void {
  const rec = useRecorder();
  const log = useLog();
  const mb = (p: unknown) => (typeof p === "string" ? p.split("/").pop() : "");
  const ch = (i: unknown) => String(i).padStart(2, "0");
  switch (ev.name) {
    case "session_started":
      log.push("rec", `session ${ev.session_id}${ev.device_name ? ` · ${ev.device_name}` : ""}`, [], "▶");
      break;
    case "chunk_closed":
      log.push("rec", `chunk ${ch(ev.index)} closed · ${mb(ev.file_path)}`, [], "▣");
      break;
    case "chunk_uploaded":
      log.push("rec", `chunk ${ch(ev.index)} → s3`, [], "⇪");
      break;
    case "chunk_saved":
      log.push("rec", `chunk ${ch(ev.index)} saved locally`, [], "▣");
      break;
    case "job_queued":
      log.push("rec", `${ev.job} queued · chunk ${ch(ev.index)}`, [], "⧗");
      break;
    case "upload_failed":
      rec.failSeq++;
      log.push("fault", `chunk ${ch(ev.index)} upload failed${ev.error ? ` · ${ev.error}` : ""}`, [], "⚠");
      notify("negative", `Chunk ${ch(ev.index)} upload failed`, String(ev.error ?? ""));
      break;
    case "note_added":
      log.push("rec", `note: ${ev.text}`, [], "✎");
      break;
    case "screenshot_taken":
      rec.shotSeq++;
      log.push("rec", `screenshot${ev.output ? ` ${ev.output}` : ""}`, [], "⌗");
      break;
    case "error":
      log.push("fault", `recorder: ${ev.message}`, [], "⚠");
      notify("warning", "Recorder", String(ev.message ?? ""));
      break;
    case "ambient_opened":
      log.push("rec", "ambient: conversation detected, listening…", [], "◌");
      useHudUi().openAmbient(); // the window shows the take is live and steers it
      break;
    case "ambient_promoted":
      log.push("rec", `ambient: recording “${ev.title || ev.label}” as ${ev.label}`, [], "◉");
      useHudUi().openAmbient();
      break;
    case "ambient_rejected":
      log.push("rec", `ambient: not kept${ev.reason ? ` · ${ev.reason}` : ""}`, [], "○");
      break;
    case "ambient_undecided":
      log.push("rec", `ambient: kept for review${ev.reason ? ` · ${ev.reason}` : ""}`, [], "◐");
      break;
    case "ambient_published":
      log.push("rec", `ambient: ${ev.label} uploaded · diarize queued`, [], "⇪");
      notify("positive", "Conversation saved", String(ev.label ?? ""));
      break;
    case "ambient_failed":
      log.push("fault", `ambient: ${ev.label || ev.id} upload failed${ev.error ? ` · ${ev.error}` : ""}`, [], "⚠");
      notify("negative", "Ambient upload failed", String(ev.error ?? ""));
      break;
    case "ambient_discarded":
      log.push("rec", `ambient: discarded ${ev.label || ev.id}`, [], "✕");
      break;
    case "session_stopped":
      rec.stopSeq++;
      log.push("rec", `session ${ev.session_id} · ${fmtClock(Number(ev.elapsed_sec ?? 0))} · ${ev.chunks} chunks`, [], "■");
      notify("info", "Recording stopped", `${fmtClock(Number(ev.elapsed_sec ?? 0))} · ${ev.chunks} chunks`);
      break;
  }
}

export function installRecorderFeed(): void {
  const rec = useRecorder();
  onServerMessage("hello", (msg) => applyHelloRecorder((msg as { recorder?: unknown }).recorder));
  onServerMessage("recorder", (msg) => {
    const m = msg as unknown as { op: string; [k: string]: unknown };
    if (m.op === "status") {
      const { type: _t, op: _o, ...s } = m;
      rec.setStatus(s as unknown as RecStatus);
    } else if (m.op === "level" || m.op === "ambient_level") {
      const peaks = Array.isArray(m.peaks) ? (m.peaks as unknown[]).map(Number).filter(Number.isFinite) : [];
      if (m.op === "level") rec.pushLevel(Number(m.db ?? -90), peaks);
      else rec.pushAmbientLevel(Number(m.db ?? -90), peaks);
    } else if (m.op === "event") {
      onRecorderEvent(m as unknown as RecEvent);
    }
  });
  onServerMessage("settings_applied", (msg) => {
    const m = msg as unknown as { daemon: string; live: string[]; restart: string[]; restart_pending: string[] };
    const parts = [`${m.live.length} live`];
    if (m.restart.length) parts.push(`${m.restart.length} need a restart`);
    notify("positive", `PATCH APPLIED · ${m.daemon.toUpperCase()}`, parts.join(" · "));
  });
}

/** hello.recorder: the status for late clients. */
export function applyHelloRecorder(s: unknown): void {
  if (s && typeof s === "object") useRecorder().setStatus(s as RecStatus);
}
