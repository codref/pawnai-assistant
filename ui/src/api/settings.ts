// Settings UI API: both daemons share one shape (configui/spec.py on the server).
import { api } from "./http";

export type Daemon = "assistant" | "recorder";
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
  recording?: boolean;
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
  restart_when?: "now" | "after_session";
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
  testVoice: (body: Record<string, unknown>) => api<{ synth_ms: number; duration_ms: number }>("POST", "/api/voices/test", body),
  testS3: (changes: Record<string, unknown>) => api<{ ok: boolean; bucket?: string; error?: string | null }>("POST", "/api/settings/recorder/test-s3", { changes }),
};

export const recorderApi = {
  act: (action: "start" | "stop" | "flush" | "screenshot") => api("POST", `/api/recorder/${action}`, {}),
  note: (text: string) => api("POST", "/api/recorder/note", { text }),
};
