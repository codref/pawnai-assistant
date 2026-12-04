// Wire the socket to the stores: one place that knows every server message.
import type {
  AudioRouteMessage,
  CommandsMessage,
  GainMessage,
  Hello,
  HudEvent,
  LanguageMessage,
  MeterMessage,
  ServerMessage,
  StatusMessage,
  UiMessage,
} from "@/api/protocol";
import { socket } from "@/api/socket";
import { useAudioRoute } from "@/stores/audioRoute";
import { useCommands } from "@/stores/commands";
import { useGain } from "@/stores/gain";
import { useLanguage } from "@/stores/language";
import { useLog } from "@/stores/log";
import { usePrompt } from "@/stores/prompt";
import { useTelemetry } from "@/stores/telemetry";
import { useWidgets } from "@/stores/widgets";
import { frameBatch } from "./frame";
import { installLegacyGlobal, loadAssets } from "./legacyWidgets";

type Handler = (msg: ServerMessage) => void;
const extra = new Map<string, Handler>();

/** Later features (recorder, settings) register their own message types here. */
export function onServerMessage(type: string, fn: Handler): void {
  extra.set(type, fn);
}

/** "EN · " or "IT (heard FR 54%) · " for a transcript line; "" without language info. */
export function langTag(ev: { text?: string; language?: string | null; detected?: string | null; language_prob?: number | null }): string {
  if (!ev.text || !ev.language) return "";
  const lang = ev.language.toUpperCase();
  if (ev.detected && ev.detected !== ev.language) {
    return `${lang} (heard ${ev.detected.toUpperCase()} ${Math.round((ev.language_prob ?? 0) * 100)}%) · `;
  }
  return `${lang} · `;
}

export function installHud(): void {
  installLegacyGlobal();
  const tel = useTelemetry();
  const log = useLog();
  const commands = useCommands();
  const gain = useGain();
  const language = useLanguage();
  const audioRoute = useAudioRoute();
  const widgets = useWidgets();
  const prompt = usePrompt();
  const applyMeter = frameBatch((m: MeterMessage) => tel.applyMeter(m));

  function onEvent(ev: HudEvent) {
    switch (ev.name) {
      case "state":
        tel.setState(ev.state);
        break;
      case "beep":
        tel.setState("AWAKE");
        tel.beepSeq++;
        break;
      case "partial":
        if (ev.text) log.showPartial(ev.text);
        break;
      case "transcript": {
        log.dropPartial();
        const text = ev.text || (ev.reason ? `(empty utterance — ${ev.reason})` : "(empty utterance)");
        const typed = ev.source === "typed";
        const meta = typed
          ? `${langTag(ev)}typed in the HUD`
          : `${langTag(ev)}${ev.duration_ms} ms audio · ${ev.infer_ms} ms infer · rtf ${ev.rtf}${ev.engine ? " · " + ev.engine : ""}`;
        const entry = log.push("utt", text, [{ cls: "meta", text: meta }], typed ? "⌨" : undefined);
        if (!ev.text) entry.kind = "note";
        tel.lastUtterance = { duration_ms: ev.duration_ms, infer_ms: ev.infer_ms, rtf: ev.rtf };
        break;
      }
      case "intent": {
        const slots = Object.entries(ev.slots || {})
          .map(([k, v]) => `${k}=${v}`)
          .join(" ");
        const label = slots ? `${ev.intent} ${slots}` : ev.intent;
        tel.lastIntent = { intent: label, source: ev.source, parse_ms: ev.parse_ms };
        log.appendToLatest({ cls: "intent", text: `→ ${label} · ${ev.source} · ${ev.parse_ms} ms` });
        break;
      }
      case "reply":
        tel.ttsMs = ev.tts_ms;
        {
          // Silent: a recording mutes PAWN, the reply is shown only.
          const text = ev.silent ? `${ev.text} (text only)` : ev.text;
          if (ev.kind === "alert") log.alert(text, ev.seq || 0);
          else log.reply(text, ev.seq || 0);
        }
        break;
      case "hushed":
        log.appendToLatest({ cls: "barge", text: "■ stopped from the HUD" });
        break;
      case "prompt_rejected":
        log.push(
          "note",
          ev.reason === "busy"
            ? `Not sent — PAWN is busy: ${ev.text}`
            : ev.reason === "unavailable"
              ? "Typed prompts need the intent parser (intent.enabled)."
              : "Empty prompt.",
        );
        break;
      case "barge_in":
        tel.bargeSeq++;
        log.appendToLatest({ cls: "barge", text: `✂ cut off (wake ${ev.score})` });
        break;
      case "aec":
        log.push("note", ev.active ? `AEC on · ${ev.message}` : `AEC off · ${ev.message}`);
        break;
      case "restarting":
        log.push("note", "PAWN is restarting…", [], "↻");
        break;
      case "fault":
        tel.setState("FAULT");
        tel.faultSeq++;
        log.push("fault", `FAULT: ${ev.message}`);
        break;
    }
  }

  socket.on((msg) => {
    switch (msg.type) {
      case "hello": {
        const h = msg as Hello;
        tel.wakeModel = h.wake_model;
        tel.applyStatus({
          wake_threshold: h.wake_threshold,
          device_name: h.device_name,
          sample_rate: h.sample_rate,
          ...(h.status as Partial<StatusMessage>),
        });
        if (typeof h.status?.state === "string") tel.setState(h.status.state);
        gain.gain = h.gain ?? null;
        language.apply(h.language);
        audioRoute.apply(h.audio_route);
        prompt.setPresets(h.prompts);
        if (typeof h.now_ms === "number") widgets.clockSkew = h.now_ms - Date.now();
        commands.set(h.commands || []);
        void loadAssets(h.assets);
        widgets.replay(h.ui || []);
        extra.get("hello")?.(msg);
        break;
      }
      case "meter":
        applyMeter(msg as MeterMessage);
        break;
      case "status":
        tel.applyStatus(msg as StatusMessage);
        break;
      case "event":
        onEvent(msg as HudEvent);
        break;
      case "gain": {
        const { type: _t, ...g } = msg as GainMessage;
        gain.gain = g;
        break;
      }
      case "language":
        language.apply(msg as LanguageMessage);
        break;
      case "audio_route":
        audioRoute.apply(msg as AudioRouteMessage);
        break;
      case "commands":
        commands.set((msg as CommandsMessage).commands);
        break;
      case "ui":
        widgets.handle(msg as UiMessage);
        break;
      default:
        extra.get(msg.type)?.(msg);
    }
  });
}
