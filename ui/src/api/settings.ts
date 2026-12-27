// Settings UI API (configui/spec.py on the server). One YAML: the recorder's settings
// are its `recorder.*` section.
import { api } from "./http";

export type Daemon = "assistant";
export type Apply = "live" | "restart" | "next_session";
export type Kind = "bool" | "int" | "float" | "str" | "text" | "enum" | "list" | "map" | "secret" | "device";

export interface FieldSpec {
  path: string;
  key: string;
  kind: Kind;
  label: string;
  help: string;
  apply: Apply;
  default: unknown;
  nullable: boolean;
  min?: number;
  max?: number;
  step?: number;
  unit?: string;
  widget?: string;
  null_label?: string;
  options?: unknown[];
  free?: boolean;
  advanced?: boolean;
}

export interface SectionSpec {
  path: string;
  title: string;
  help: string;
  group: string;
  fields: FieldSpec[];
}

export interface FieldValue {
  value: unknown;
  set: boolean;
}

export interface SettingsDoc {
  daemon: Daemon;
  path: string;
  exists: boolean;
  schema: { daemon: Daemon; sections: SectionSpec[] };
  values: Record<string, FieldValue>;
  overridden: string[];
  can_revert: boolean;
  restart_pending: string[];
}

export interface DiffRow {
  path: string;
  old: unknown;
  new: unknown;
  reset?: boolean;
}

export interface CheckResult {
  ok: boolean;
  errors: Record<string, string>;
  diff: DiffRow[];
  apply: Record<Apply, string[]>;
}

export interface SaveResult extends Partial<CheckResult> {
  saved: boolean;
  applied_live?: string[];
  restart_pending?: string[];
}

export interface Edit {
  changes: Record<string, unknown>;
  reset: string[];
}

const base = (d: Daemon) => `/api/settings/${d}`;

export const settingsApi = {
  get: (d: Daemon) => api<SettingsDoc>("GET", base(d)),
  validate: (d: Daemon, e: Edit) => api<CheckResult>("POST", `${base(d)}/validate`, e),
  save: (d: Daemon, e: Edit) => api<SaveResult>("PATCH", base(d), e),
  revert: (d: Daemon) => api<SaveResult>("POST", `${base(d)}/revert`),
  restart: () => api<{ ok: boolean }>("POST", "/api/system/restart"),
  devices: () =>
    api<{ active: string | null; devices: { index: number; name: string; hostapi: string; channels: number; default_samplerate: number; skip: boolean }[] }>(
      "GET",
      "/api/audio/devices",
    ),
  voices: () =>
    api<{ online: boolean; current: string; voices: { id: string; locale: string; name: string; quality: string; speakers: number; size_mb: number; installed: boolean }[] }>(
      "GET",
      "/api/voices",
    ),
  backendModels: () =>
    api<{ online: boolean; error?: string; default?: string | null; picked: Record<string, string>; models: { id: string; provider: string }[] }>(
      "GET",
      "/api/backends/models",
    ),
  testVoice: (body: Record<string, unknown>) => api<{ synth_ms: number; duration_ms: number }>("POST", "/api/voices/test", body),
  testS3: (changes: Record<string, unknown>) => api<{ ok: boolean; bucket?: string; error?: string | null }>("POST", "/api/settings/assistant/test-s3", { changes }),
};

export interface RecStartBody {
  /** Empty / null = auto-generated name; a past session's label adds this take to it. */
  label?: string | null;
  sink?: string | null;
  device_id?: number | null;
  /** Planner event this take records: the server links the two. */
  event_id?: string;
}

/** The planned call running now or about to start. */
export interface RecEvent {
  event_id: string;
  title: string;
  start: string;
  label: string;
}

export interface CombinedStatus {
  available: boolean;
  active: boolean;
  monitor?: string;
  persisted?: boolean;
  config_file?: string;
  loopbacks?: { module: string; source: string }[];
  ensure_on_start?: boolean;
  steps?: string[];
  error?: string | null;
}

export type CombinedAction = "create" | "recreate" | "remove" | "persist" | "unpersist";

export interface RecStartOptions {
  recording: boolean;
  sessions: { label: string; started_at?: string | null; takes: number; named: boolean }[];
  devices: { id: number; name: string; is_default: boolean }[];
  sinks: { name: string; monitor: string; description: string; state: string }[];
  combined: CombinedStatus;
  defaults: { sink?: string | null; device_id?: number | null };
}

export interface AmbientCandidate {
  id: string;
  state: string; // listening | checking | promoted | rejected | undecided | discarded | published | failed
  label: string;
  title: string;
  reason: string;
  started_at?: string | null;
  closed: boolean;
  closed_at?: string | null;
  close_reason?: string;
  speech_s: number;
  duration_s: number;
  error?: string | null;
}

export type CandidateAction = "promote" | "discard" | "rename";

/** A PulseAudio capture source ambient can listen on (``kind``: what a sink plays, or a mic). */
export interface AmbientSource {
  name: string;
  description: string;
  kind: "monitor" | "mic";
  default: boolean;
}

export const recorderApi = {
  ambient: (on: boolean) => api("POST", `/api/recorder/ambient/${on ? "enable" : "disable"}`, {}),
  cut: (label?: string) =>
    api<{ candidate: AmbientCandidate | null }>("POST", "/api/recorder/ambient/cut", label ? { label } : {}),
  sources: () => api<{ sources: AmbientSource[]; current: string }>("GET", "/api/recorder/ambient/sources"),
  meter: (on: boolean) => api("POST", "/api/recorder/ambient/meter", { on }),
  setSource: (source: string) => api("POST", "/api/recorder/ambient/source", { source }),
  candidate: (id: string, action: CandidateAction, label?: string) =>
    api("POST", `/api/recorder/ambient/candidates/${encodeURIComponent(id)}/${action}`, label ? { label } : {}),
  act: (action: "start" | "stop" | "flush" | "mark" | "screenshot") => api("POST", `/api/recorder/${action}`, {}),
  start: (body: RecStartBody = {}) => api("POST", "/api/recorder/start", { label: null, ...body }),
  options: () => api<RecStartOptions>("GET", "/api/recorder/options"),
  event: () => api<{ event: RecEvent | null }>("GET", "/api/recorder/event"),
  combined: (action: CombinedAction) => api<CombinedStatus>("POST", `/api/recorder/combined/${action}`, {}),
  note: (text: string) => api("POST", "/api/recorder/note", { text }),
};
