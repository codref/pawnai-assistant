// Listen mode + "stop speaking": mirrors status.wake_paused / wake_pause_reason /
// wake_override (a recording auto-mutes PAWN; the mic chip overrides either way).
import { defineStore } from "pinia";
import { computed } from "vue";
import { socket } from "@/api/socket";
import { useTelemetry } from "./telemetry";

export type PauseReason = "user" | "recording" | null;

const BUSY = ["BUSY", "THINK", "SPEAK"];

export const useListen = defineStore("listen", () => {
  const tel = useTelemetry();

  const paused = computed(() => !!tel.status.wake_paused);
  const reason = computed<PauseReason>(() => (tel.status.wake_pause_reason as PauseReason) ?? null);
  /** null = follows recordings; true / false = forced muted / live. */
  const override = computed<boolean | null>(() => tel.status.wake_override ?? null);
  /** A recording that mutes PAWN runs (listen.mute_while_recording). */
  const recording = computed(() => !!tel.status.recording_active);
  /** PAWN is working on / speaking a reply: the stop button applies. */
  const busy = computed(() => BUSY.includes(tel.state));

  /** true = mute, false = listen, null = follow recordings again. */
  function set(next: boolean | null): boolean {
    return socket.send({ type: "set_listen", paused: next });
  }

  /** Flip mute; landing on what auto would pick drops the override. */
  function toggle(): boolean {
    const want = !paused.value;
    return set(want === recording.value ? null : want);
  }

  /** Cut PAWN off now (no re-listen). False when there is nothing to stop. */
  function stopSpeaking(): boolean {
    if (!busy.value) return false;
    return socket.send({ type: "stop_speaking" });
  }

  return { paused, reason, override, recording, busy, set, toggle, stopSpeaking };
});
