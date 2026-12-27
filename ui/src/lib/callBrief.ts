// Call briefing (commands/builtin/calls): the card's data and its countdown.
export interface CallBrief {
  event_id: string;
  title: string;
  start: string;
  end: string;
  start_ms: number;
  attendees: string[];
  topics: string[];
  commitments: string[];
  prep: string;
  prep_state: "" | "writing" | "ready" | "failed";
  join_url: string;
  session: string;
  error: string;
}

/** "in 9 min", "in 40 s", "now", "started 3 min ago". */
export function untilStart(startMs: number, nowMs: number): string {
  const s = Math.round((startMs - nowMs) / 1000);
  if (s >= 90) return `in ${Math.round(s / 60)} min`;
  if (s > 0) return `in ${s} s`;
  if (s > -60) return "now";
  return `started ${Math.floor(-s / 60)} min ago`;
}

/** Attendees without their addresses. */
export const personName = (raw: string) => raw.replace(/\s*[<(].*$/, "").trim() || raw;
