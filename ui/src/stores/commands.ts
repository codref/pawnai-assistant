import { defineStore } from "pinia";
import { ref } from "vue";
import type { CommandInfo } from "@/api/protocol";
import { socket } from "@/api/socket";

export interface IntentInfo {
  name: string;
  slots?: string[];
  example?: string;
  description?: string;
}

export const useCommands = defineStore("commands", () => {
  const list = ref<CommandInfo[]>([]);
  const pending = ref(new Set<string>());

  function set(next: CommandInfo[]) {
    list.value = next || [];
    pending.value = new Set();
  }

  function toggle(name: string, enabled: boolean) {
    if (socket.send({ type: "set_command", name, enabled })) {
      pending.value = new Set([...pending.value, name]);
    }
  }

  return { list, pending, set, toggle };
});
