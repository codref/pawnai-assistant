// The transcript / event log: newest first, capped. Same lines as the old HUD, plus
// recorder and settings lines from later phases.
import { defineStore } from "pinia";
import { ref } from "vue";
import type { AmbientCandidate } from "@/api/settings";

export type LineKind = "utt" | "partial" | "alert" | "note" | "fault" | "rec";
export interface SubLine {
  cls: "meta" | "intent" | "reply" | "barge";
  text: string;
}
export interface LogEntry {
  id: number;
  kind: LineKind;
  text: string;
  icon?: string;
  subs: SubLine[];
  at: number;
  /** An ambient conversation: one entry per candidate, updated in place (keep / delete inline). */
  ambient?: AmbientCandidate;
}

/** Candidate states still waiting for the listener or the user: never evicted by the cap. */
export const AMBIENT_OPEN = new Set(["listening", "checking", "promoted", "undecided", "rejected", "failed"]);
const pinned = (e: LogEntry) => !!e.ambient && AMBIENT_OPEN.has(e.ambient.state);

export const LOG_MAX = 40;

export const useLog = defineStore("log", () => {
  const entries = ref<LogEntry[]>([]);
  let serial = 0;

  function push(kind: LineKind, text: string, subs: SubLine[] = [], icon?: string): LogEntry {
    const entry: LogEntry = { id: ++serial, kind, text, subs, icon, at: Date.now() };
    entries.value.unshift(entry);
    trim();
    return entries.value[0];
  }

  /** Cap the log, dropping the oldest lines first but keeping undecided conversations. */
  function trim() {
    const list = entries.value;
    for (let i = list.length - 1; list.length > LOG_MAX && i >= 0; i--) if (!pinned(list[i])) list.splice(i, 1);
  }

  /**
   * The timeline line of an ambient conversation: created when first seen (at its
   * start time, so a late client gets the backlog in order), then updated in place.
   */
  function ambient(cand: AmbientCandidate, text?: string, icon?: string, kind: LineKind = "rec"): LogEntry {
    const found = entries.value.find((e) => e.ambient?.id === cand.id);
    if (found) {
      found.ambient = { ...found.ambient, ...cand };
      if (text !== undefined) {
        found.text = text;
        found.kind = kind;
        if (icon !== undefined) found.icon = icon;
      }
      return found;
    }
    const at = cand.started_at ? new Date(cand.started_at).getTime() : Date.now();
    const entry: LogEntry = { id: ++serial, kind, text: text ?? "", subs: [], icon, at, ambient: cand };
    // Newest first: slot it before the first line older than the conversation.
    const list = entries.value;
    let i = 0;
    while (i < list.length && list[i].at > at) i++;
    list.splice(Number.isFinite(at) ? i : 0, 0, entry);
    trim();
    return entry;
  }

  function latest(): LogEntry | undefined {
    return entries.value[0];
  }

  function dropPartial() {
    if (entries.value[0]?.kind === "partial") entries.value.shift();
  }

  function showPartial(text: string) {
    const first = entries.value[0];
    if (first?.kind === "partial") first.text = `${text} …`;
    else push("partial", `${text} …`);
  }

  function appendToLatest(sub: SubLine) {
    entries.value[0]?.subs.push(sub);
  }

  /** Phrased replies stream: seq > 0 replaces the reply line opened by seq 0. */
  function reply(text: string, seq: number) {
    const first = entries.value[0];
    const subs = first?.subs.filter((s) => s.cls === "reply") ?? [];
    if (seq > 0 && subs.length) subs[subs.length - 1].text = `PAWN: ${text}`;
    else appendToLatest({ cls: "reply", text: `PAWN: ${text}` });
  }

  function alert(text: string, seq: number) {
    const first = entries.value[0];
    if (seq > 0 && first?.kind === "alert") first.text = text;
    else push("alert", text, [], "⏰");
  }

  return { entries, push, ambient, latest, dropPartial, showPartial, appendToLatest, reply, alert };
});
