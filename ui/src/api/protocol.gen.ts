/* Generated from contracts/hud-protocol.schema.json by `npm run gen:types`. Do not edit. */

/**
 * Pawn Assistant HUD WebSocket protocol (/ws). Generated from pawn_assistant/server/protocol.py: pawn-assistant protocol-schema -o <file>.
 */
export interface PawnHudProtocol {}
/**
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "AecEvent".
 */
export interface AecEvent {
  type: "event";
  name: "aec";
  active: boolean;
  message: string;
}
/**
 * A mic + speaker pair on one card, guessed from PipeWire properties.
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "AudioRoute".
 */
export interface AudioRoute {
  id: string;
  label: string;
  kind: string;
  sink: string;
  source: string;
  sink_label?: string;
  source_label?: string;
}
/**
 * Server → client on hello and after ``set_audio_route``: PAWN's mic + speaker.
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "AudioRouteMessage".
 */
export interface AudioRouteMessage {
  type: "audio_route";
  current: string;
  pending: string | null;
  routes: AudioRoute[];
  error: string | null;
}
/**
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "BargeInEvent".
 */
export interface BargeInEvent {
  type: "event";
  name: "barge_in";
  score: number;
}
/**
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "BeepEvent".
 */
export interface BeepEvent {
  type: "event";
  name: "beep";
}
/**
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "CommandInfo".
 */
export interface CommandInfo {
  name: string;
  title: string;
  description: string;
  core: boolean;
  enabled: boolean;
  active: boolean;
  intents: {
    [k: string]: unknown;
  }[];
}
/**
 * Server → all clients after a toggle (also ``hello.commands``).
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "CommandsMessage".
 */
export interface CommandsMessage {
  type: "commands";
  commands: CommandInfo[];
}
/**
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "FaultEvent".
 */
export interface FaultEvent {
  type: "event";
  name: "fault";
  message: string;
}
/**
 * Server → client on hello and after every ``set_gain``.
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "GainMessage".
 */
export interface GainMessage {
  type: "gain";
  backend: "alsa" | "software";
  label: string;
  value: number;
  min: number;
  max: number;
  step: number;
  unit: string;
  db: number | null;
}
/**
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "HelloMessage".
 */
export interface HelloMessage {
  type: "hello";
  protocol: number;
  wake_model: string;
  wake_threshold: number;
  device_name: string;
  sample_rate: number;
  status: {
    [k: string]: unknown;
  };
  gain: {
    [k: string]: unknown;
  } | null;
  language: {
    [k: string]: unknown;
  } | null;
  audio_route: {
    [k: string]: unknown;
  } | null;
  commands: {
    [k: string]: unknown;
  }[];
  assets: {
    [k: string]: unknown;
  };
  ui: {
    [k: string]: unknown;
  }[];
  now_ms: number | null;
  prompts: PromptPreset[];
}
/**
 * A prompt dock button (``hud.prompts``): ``text`` is sent as if typed.
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "PromptPreset".
 */
export interface PromptPreset {
  label: string;
  text: string;
  when: "always" | "recording" | "idle";
}
/**
 * The HUD stopped PAWN mid-reply (``stop_speaking``): the turn ends in IDLE.
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "HushedEvent".
 */
export interface HushedEvent {
  type: "event";
  name: "hushed";
}
/**
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "IntentEvent".
 */
export interface IntentEvent {
  type: "event";
  name: "intent";
  intent: string;
  slots: {
    [k: string]: unknown;
  };
  source: "fastpath" | "llm" | "none" | "floor";
  parse_ms: number;
}
/**
 * Server → client on hello, after ``set_language`` and after each turn.
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "LanguageMessage".
 */
export interface LanguageMessage {
  type: "language";
  mode: string;
  current: string;
  allowed: string[];
  detected: string | null;
  prob: number;
  kept: boolean;
}
/**
 * Server → client, fast fields (protocol 2).
 *
 * Sent at ``hud.meter_hz`` while PAWN is not ``IDLE`` or when the client subscribed
 * with ``meter: "fast"``; otherwise at most ``hud.idle_meter_hz``.
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "MeterMessage".
 */
export interface MeterMessage {
  type: "meter";
  rms_db: number;
  peak_db: number;
  wake_score: number;
  vad_prob: number;
  silence_ms: number;
  state: string;
  since_ms: number;
  queue_depth: number;
}
/**
 * Protocol-1 meter: the v2 meter merged with the last status (old HUD shape).
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "MeterMessageV1".
 */
export interface MeterMessageV1 {
  type: "meter";
  rms_db: number;
  peak_db: number;
  wake_score: number;
  vad_prob: number;
  silence_ms: number;
  state: string;
  since_ms: number;
  queue_depth: number;
  wake_threshold: number;
  rss_mb: number;
  overruns: number;
  whisper_resident: boolean;
  llm_resident: boolean;
  tts_resident: boolean;
  device_name: string;
  sample_rate: number;
  stream_rate: number | null;
}
/**
 * Streaming ASR hypothesis while LISTEN (replaced by the final transcript).
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "PartialEvent".
 */
export interface PartialEvent {
  type: "event";
  name: "partial";
  text: string;
}
/**
 * Client → server: run ``text`` like a spoken command (text-only replies while recording).
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "PromptMessage".
 */
export interface PromptMessage {
  type: "prompt";
  text: string;
}
/**
 * Sent to the one client whose ``prompt`` could not run now.
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "PromptRejectedEvent".
 */
export interface PromptRejectedEvent {
  type: "event";
  name: "prompt_rejected";
  text: string;
  reason: "busy" | "empty" | "unavailable";
}
/**
 * ``seq`` 0 opens a reply line; ``seq`` > 0 replaces it (phrased replies stream).
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "ReplyEvent".
 */
export interface ReplyEvent {
  type: "event";
  name: "reply";
  kind: "reply" | "alert";
  text: string;
  seq: number;
  tts_ms: number;
  silent: boolean;
  [k: string]: unknown;
}
/**
 * Client → server: switch PAWN only (desktop defaults stay); ``id: null`` = rescan.
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "SetAudioRouteMessage".
 */
export interface SetAudioRouteMessage {
  type: "set_audio_route";
  id: string | null;
}
/**
 * Client → server: enable/disable a command plugin (persisted).
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "SetCommandMessage".
 */
export interface SetCommandMessage {
  type: "set_command";
  name: string;
  enabled: boolean;
}
/**
 * Client → server: percent for ``alsa``, dB for ``software``.
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "SetGainMessage".
 */
export interface SetGainMessage {
  type: "set_gain";
  value: number;
}
/**
 * Client → server: ``auto`` or lock to one of ``allowed`` (persisted).
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "SetLanguageMessage".
 */
export interface SetLanguageMessage {
  type: "set_language";
  mode: string;
}
/**
 * Client → server: force the wake word paused / live, or ``null`` to follow recordings.
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "SetListenMessage".
 */
export interface SetListenMessage {
  type: "set_listen";
  paused: boolean | null;
}
/**
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "StateEvent".
 */
export interface StateEvent {
  type: "event";
  name: "state";
  state: string;
  since_ms: number;
}
/**
 * Server → protocol-2 clients: slow fields, only on change (≤ 1 Hz).
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "StatusMessage".
 */
export interface StatusMessage {
  type: "status";
  wake_threshold: number;
  rss_mb: number;
  overruns: number;
  whisper_resident: boolean;
  llm_resident: boolean;
  tts_resident: boolean;
  device_name: string;
  sample_rate: number;
  stream_rate: number | null;
  wake_paused: boolean;
  wake_pause_reason: ("user" | "recording") | null;
  wake_override: boolean | null;
  recording_active: boolean;
  listen_mode: "live" | "take" | "paused";
  llm_backend: string | null;
  tts_backend: string | null;
  asr_backend: string | null;
  remote_down: string | null;
}
/**
 * Client → server: cut PAWN off now; the turn ends in IDLE (no re-listen).
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "StopSpeakingMessage".
 */
export interface StopSpeakingMessage {
  type: "stop_speaking";
}
/**
 * Client → server: pick the protocol and the meter rate.
 *
 * A client that never sends this is protocol 1 with the ``slow`` meter. Send it again
 * any time to switch (e.g. ``fast`` while a diagnostics view is open).
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "SubscribeMessage".
 */
export interface SubscribeMessage {
  type: "subscribe";
  protocol: number;
  meter: "slow" | "fast";
}
/**
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "TranscriptEvent".
 */
export interface TranscriptEvent {
  type: "event";
  name: "transcript";
  text: string;
  duration_ms: number;
  infer_ms: number;
  rtf: number;
  engine: string | null;
  reason: string | null;
  language: string | null;
  detected: string | null;
  language_prob: number | null;
  source: "typed" | null;
}
/**
 * Client → server: a widget control was used (routed to the owning command).
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "UiActionMessage".
 */
export interface UiActionMessage {
  type: "ui_action";
  id: string;
  action: string;
  data: {
    [k: string]: unknown;
  };
}
/**
 * Server → client: a command opens/updates/closes a HUD window.
 *
 * ``update`` carries only the changed ``data`` keys; ``hello.ui`` replays every
 * open window (``op: open``) to late clients.
 *
 * This interface was referenced by `PawnHudProtocol`'s JSON-Schema
 * via the `definition` "UiMessage".
 */
export interface UiMessage {
  type: "ui";
  op: "open" | "update" | "close";
  id: string;
  kind: string | null;
  command: string | null;
  title: string | null;
  anchor: string | null;
  data: {
    [k: string]: unknown;
  };
}
