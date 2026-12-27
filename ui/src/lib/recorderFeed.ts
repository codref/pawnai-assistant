// {"type":"recorder"} → recorder store, log lines, notifications.
// {"type":"settings_applied"} → toast (+ restart hint).
import { Notify } from "quasar";
import type { RecStatus } from "@/stores/recorder";
import { useRecorder, fmtClock } from "@/stores/recorder";
import { useLog, type LineKind } from "@/stores/log";
import type { AmbientCandidate } from "@/api/settings";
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

const candOf = (ev: RecEvent): AmbientCandidate => {
  const { name: _n, ...c } = ev;
  return c as unknown as AmbientCandidate;
};

/** The one-line state of an ambient conversation in the transcript (title and actions render apart). */
export function ambientText(c: AmbientCandidate): { text: string; icon: string; kind: LineKind } {
  const why = c.reason ? ` · ${c.reason}` : "";
  switch (c.state) {
    case "listening":
      return { text: "ambient · conversation detected, listening…", icon: "◌", kind: "rec" };
    case "checking":
      return { text: "ambient · checking whether to keep it…", icon: "◌", kind: "rec" };
    case "promoted":
      return { text: `ambient · recording as ${c.label}`, icon: "◉", kind: "rec" };
    case "rejected":
      return { text: `ambient · will be dropped${why}`, icon: "○", kind: "rec" };
    case "undecided":
      return { text: `ambient · keep it?${why}`, icon: "◐", kind: "alert" };
    case "published":
      return { text: `ambient · ${c.label} uploaded · diarize queued`, icon: "⇪", kind: "rec" };
    case "failed":
      return { text: `ambient · upload failed${c.error ? ` · ${c.error}` : ""}`, icon: "⚠", kind: "fault" };
    case "discarded":
      return { text: "ambient · discarded", icon: "✕", kind: "note" };
    default:
      return { text: `ambient · ${c.state}`, icon: "◌", kind: "rec" };
  }
}

function ambientLine(c: AmbientCandidate) {
  if (!c.id) return;
  const { text, icon, kind } = ambientText(c);
  useLog().ambient(c, text, icon, kind);
}

/** Every conversation the listener reports (open, or waiting for review) has its transcript line. */
export function syncAmbient(s: RecStatus): void {
  const a = s.ambient;
  if (!a) return;
  const list = [...(a.kept ?? []), ...(a.current ? [a.current] : [])];
  list.sort((x, y) => String(x.started_at ?? "").localeCompare(String(y.started_at ?? "")));
  list.forEach(ambientLine);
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
      log.push("fault", `chunk ${ch(ev.index)} not uploaded yet, will retry${ev.error ? ` · ${ev.error}` : ""}`, [], "⚠");
      notify("warning", `Chunk ${ch(ev.index)} not uploaded yet`, `It is saved here and will be retried. ${ev.error ?? ""}`.trim());
      break;
    case "source_lost":
      log.push("fault", `NO SIGNAL · ${ev.error ?? "the source stopped"}`, [], "⚠");
      notify("negative", "Recording: no signal", "No audio arrives from the source. Trying to reconnect…");
      break;
    case "source_restored":
      log.push("rec", `signal back · ${Math.round(Number(ev.gap_sec ?? 0))} s lost`, [], "▶");
      notify("positive", "Recording: signal is back", `${Math.round(Number(ev.gap_sec ?? 0))} s were lost`);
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
    case "ambient_promoted":
    case "ambient_rejected":
    case "ambient_undecided":
    case "ambient_discarded":
      ambientLine(candOf(ev));
      break;
    case "ambient_published":
      ambientLine(candOf(ev));
      notify("positive", "Conversation saved", String(ev.label ?? ""));
      break;
    case "ambient_failed":
      ambientLine(candOf(ev));
      notify("negative", "Ambient upload failed", String(ev.error ?? ""));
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
      syncAmbient(rec.status);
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
  if (!s || typeof s !== "object") return;
  useRecorder().setStatus(s as RecStatus);
  syncAmbient(s as RecStatus);
}
