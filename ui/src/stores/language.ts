import { defineStore } from "pinia";
import { computed, ref } from "vue";
import type { LanguageMessage } from "@/api/protocol";
import { socket } from "@/api/socket";

export type LanguageState = Omit<LanguageMessage, "type">;

export const LANG_NAMES: Record<string, string> = {
  it: "Italiano",
  en: "English",
  fr: "Français",
  de: "Deutsch",
  es: "Español",
  pt: "Português",
  nl: "Nederlands",
  pl: "Polski",
  ro: "Română",
  ru: "Русский",
  uk: "Українська",
  sv: "Svenska",
  ja: "日本語",
  zh: "中文",
};

export function langName(code: string): string {
  return LANG_NAMES[code] ?? code.toUpperCase();
}

/** Turn language picked by the assistant, and the user's lock ("auto" | code). */
export const useLanguage = defineStore("language", () => {
  const state = ref<LanguageState | null>(null);

  const locked = computed(() => !!state.value && state.value.mode !== "auto");
  // Nothing to steer with one language (or none: free autodetect).
  const steerable = computed(() => (state.value?.allowed.length ?? 0) > 1);
  // Auto mode heard another language but kept the current one (low confidence).
  const kept = computed(() => {
    const s = state.value;
    return !!s && s.mode === "auto" && s.kept && !!s.detected && s.detected !== s.current;
  });

  function apply(msg: LanguageMessage | LanguageState | null | undefined) {
    if (!msg) return;
    const { type: _t, ...rest } = msg as LanguageMessage;
    state.value = rest;
  }

  /** "auto" or one of ``allowed``; the server answers with a ``language`` message. */
  function set(mode: string) {
    if (state.value && state.value.mode === mode) return;
    socket.send({ type: "set_language", mode });
  }

  return { state, locked, steerable, kept, apply, set };
});
