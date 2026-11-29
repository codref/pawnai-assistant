import { defineStore } from "pinia";
import { ref } from "vue";
import type { GainState } from "@/api/protocol";
import { socket } from "@/api/socket";

export const useGain = defineStore("gain", () => {
  const gain = ref<GainState | null>(null);
  let timer: ReturnType<typeof setTimeout> | null = null;

  function set(value: number) {
    // amixer is a subprocess on the server: one call per 120 ms is plenty.
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => socket.send({ type: "set_gain", value }), 120);
  }

  return { gain, set };
});
