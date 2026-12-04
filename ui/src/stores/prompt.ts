// Prompt dock: typed commands (routed like speech) and preset buttons (hud.prompts).
import { defineStore } from "pinia";
import { ref } from "vue";
import type { PromptPreset } from "@/api/protocol";
import { socket } from "@/api/socket";

/** The pawn plugin's quick-drop prefix ("drop: …" → note.drop, no LLM). */
export const DROP_PREFIX = "drop: ";

export const usePrompt = defineStore("prompt", () => {
  const presets = ref<PromptPreset[]>([]);

  function setPresets(list: PromptPreset[] | null | undefined) {
    presets.value = (list ?? []).filter((p) => p && p.text);
  }

  /** Presets for the current moment: ``recording`` ones only during a take, ``idle`` ones only outside. */
  function visible(recording: boolean): PromptPreset[] {
    return presets.value.filter((p) => !p.when || p.when === "always" || (p.when === "recording") === recording);
  }

  function send(text: string): boolean {
    const t = text.trim();
    if (!t) return false;
    return socket.send({ type: "prompt", text: t });
  }

  /** Quick drop to pawn-server. */
  function drop(text: string): boolean {
    const t = text.trim();
    if (!t) return false;
    return send(DROP_PREFIX + t);
  }

  return { presets, setPresets, visible, send, drop };
});
