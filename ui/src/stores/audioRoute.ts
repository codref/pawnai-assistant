// PAWN's mic + speaker combo (one card: Jabra, USB headset, built-in…). Only
// PAWN moves; the desktop defaults stay. Mirrors the server's audio_route state.
import { defineStore } from "pinia";
import { computed, ref } from "vue";
import type { AudioRoute, AudioRouteMessage } from "@/api/protocol";
import { socket } from "@/api/socket";

export type AudioRouteState = Omit<AudioRouteMessage, "type">;

export const ROUTE_ICONS: Record<string, string> = {
  speakerphone: "🔊",
  headset: "🎧",
  headphones: "🎧",
  builtin: "💻",
  other: "🎚",
  auto: "↺",
};

/** "JABRA" from "Jabra Speak2 55 MS": first word, upper-cased, for the chip. */
export function shortLabel(route: AudioRoute | null | undefined): string {
  if (!route) return "AUTO";
  if (route.kind === "builtin") return "LAPTOP";
  return (route.label.split(/\s+/)[0] || route.kind).toUpperCase();
}

export const useAudioRoute = defineStore("audioRoute", () => {
  const state = ref<AudioRouteState | null>(null);

  const routes = computed<AudioRoute[]>(() => state.value?.routes ?? []);
  const current = computed<AudioRoute | null>(
    () => routes.value.find((r) => r.id === state.value?.current) ?? null,
  );
  const pending = computed<AudioRoute | null>(
    () => routes.value.find((r) => r.id === state.value?.pending) ?? null,
  );

  function apply(msg: AudioRouteMessage | AudioRouteState | null | undefined) {
    if (!msg) return;
    const { type: _t, ...rest } = msg as AudioRouteMessage;
    state.value = rest;
  }

  /** Route id or "auto"; the server answers with an ``audio_route`` message. */
  function set(id: string): boolean {
    if (state.value && state.value.current === id && !state.value.pending) return false;
    return socket.send({ type: "set_audio_route", id });
  }

  function rescan(): boolean {
    return socket.send({ type: "set_audio_route", id: null });
  }

  /** Next detected combo (skipping "auto"): the quick office toggle. */
  function cycle(): boolean {
    const list = routes.value;
    if (!list.length) return rescan();
    const at = list.findIndex((r) => r.id === (state.value?.pending ?? state.value?.current));
    return set(list[(at + 1) % list.length].id);
  }

  return { state, routes, current, pending, apply, set, rescan, cycle };
});
