// Hand-written unions over the generated message types (src/api/protocol.gen.ts).
import type {
  AecEvent,
  AudioRouteMessage,
  BargeInEvent,
  BeepEvent,
  CommandInfo,
  CommandsMessage,
  FaultEvent,
  GainMessage,
  HelloMessage,
  HushedEvent,
  IntentEvent,
  LanguageMessage,
  MeterMessage,
  PartialEvent,
  PromptRejectedEvent,
  ReplyEvent,
  StateEvent,
  StatusMessage,
  TranscriptEvent,
  UiMessage,
} from "./protocol.gen";

export type * from "./protocol.gen";

export type PawnState =
  | "IDLE"
  | "STIR"
  | "AWAKE"
  | "LISTEN"
  | "HOLD"
  | "BUSY"
  | "THINK"
  | "SPEAK"
  | "FAULT";

export type HudEvent =
  | StateEvent
  | BeepEvent
  | PartialEvent
  | TranscriptEvent
  | IntentEvent
  | ReplyEvent
  | BargeInEvent
  | HushedEvent
  | PromptRejectedEvent
  | AecEvent
  | FaultEvent
  | { type: "event"; name: "restarting" };

export type GainState = Omit<GainMessage, "type">;

export interface Hello extends Omit<HelloMessage, "gain" | "language" | "audio_route" | "commands" | "ui" | "assets" | "status"> {
  gain: GainState | null;
  language?: LanguageMessage | null;
  audio_route?: AudioRouteMessage | null;
  commands: CommandInfo[];
  ui: UiMessage[];
  assets: { js?: string[]; css?: string[] };
  status: Record<string, unknown>;
}

export type ServerMessage =
  | Hello
  | MeterMessage
  | StatusMessage
  | (HudEvent & { type: "event" })
  | GainMessage
  | LanguageMessage
  | AudioRouteMessage
  | UiMessage
  | CommandsMessage
  // Later phases (settings, recorder) add their own; unknown types are ignored.
  | { type: string; [k: string]: unknown };

export type MeterMode = "slow" | "fast";
