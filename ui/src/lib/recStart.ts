// Start-popover helpers: the source list and the /api/recorder/start body.
import type { RecStartBody, RecStartOptions } from "@/api/settings";

export const COMBINED_MONITOR = "combined_io.monitor";
const LAST_SOURCE_KEY = "pawn.recorder.lastSource";

/** Source keys: "default" (configured default), "mic:<id>", "sink:<monitor source>". */
export interface SourceOption {
  value: string;
  label: string;
  caption?: string;
  group: "Default" | "Microphone" | "Speaker / sink";
  disabled?: boolean;
}

export function defaultLabel(o: Pick<RecStartOptions, "defaults"> | null): string {
  const d = o?.defaults ?? {};
  if (d.sink) return `settings: ${d.sink}`;
  if (d.device_id != null) return `settings: device #${d.device_id}`;
  return "system default mic";
}

export function buildSources(o: RecStartOptions | null): SourceOption[] {
  const out: SourceOption[] = [{ value: "default", label: "Default", caption: defaultLabel(o), group: "Default" }];
  if (!o) return out;
  for (const d of o.devices) {
    out.push({ value: `mic:${d.id}`, label: d.name, caption: d.is_default ? `#${d.id} · default` : `#${d.id}`, group: "Microphone" });
  }
  const monitors = new Set<string>();
  for (const s of o.sinks) {
    monitors.add(s.monitor);
    const combined = s.monitor === COMBINED_MONITOR;
    out.push({
      value: `sink:${s.monitor}`,
      label: combined ? "Mic + speaker (combined_io)" : s.description || s.name,
      caption: s.monitor,
      group: "Speaker / sink",
    });
  }
  if (!monitors.has(COMBINED_MONITOR)) {
    out.push({
      value: `sink:${COMBINED_MONITOR}`,
      label: "Mic + speaker (combined_io)",
      caption: o.combined.ensure_on_start ? "not loaded · created on start" : "not loaded · create it below",
      group: "Speaker / sink",
    });
  }
  return out;
}

/** The popover's choice as a start body. Empty name = auto-generated. */
export function toStartBody(name: string | null | undefined, source: string): RecStartBody {
  const body: RecStartBody = { label: (name ?? "").trim() || null };
  if (source.startsWith("sink:")) body.sink = source.slice(5);
  else if (source.startsWith("mic:")) {
    const id = Number(source.slice(4));
    if (Number.isInteger(id)) body.device_id = id;
  }
  return body;
}

/** Last source picked in this browser, if it is still on offer. */
export function rememberedSource(options: SourceOption[]): string {
  let saved: string | null = null;
  try {
    saved = localStorage.getItem(LAST_SOURCE_KEY);
  } catch {
    /* storage blocked */
  }
  return saved && options.some((o) => o.value === saved) ? saved : "default";
}

/** The monitor picked last, for takes started without the form (mic numbers change, so not those). */
export function rememberedSink(): string | undefined {
  try {
    const saved = localStorage.getItem(LAST_SOURCE_KEY);
    return saved?.startsWith("sink:") ? saved.slice(5) : undefined;
  } catch {
    return undefined;
  }
}

export function rememberSource(value: string): void {
  try {
    localStorage.setItem(LAST_SOURCE_KEY, value);
  } catch {
    /* storage blocked */
  }
}
