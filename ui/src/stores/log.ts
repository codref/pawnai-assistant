// The transcript / event log: newest first, capped. Same lines as the old HUD, plus
// recorder and settings lines from later phases.
import { defineStore } from "pinia";
import { ref } from "vue";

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
}

export const LOG_MAX = 40;

export const useLog = defineStore("log", () => {
  const entries = ref<LogEntry[]>([]);
  let serial = 0;

  function push(kind: LineKind, text: string, subs: SubLine[] = [], icon?: string): LogEntry {
    const entry: LogEntry = { id: ++serial, kind, text, subs, icon, at: Date.now() };
    entries.value.unshift(entry);
    if (entries.value.length > LOG_MAX) entries.value.length = LOG_MAX;
    return entries.value[0];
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

  return { entries, push, latest, dropPartial, showPartial, appendToLatest, reply, alert };
});
