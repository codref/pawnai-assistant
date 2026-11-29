// Command windows: plugins open/update/close them with {"type":"ui"} messages
// (commands/ui.py). Each one becomes a HUD window whose body is a native widget
// (components/widgets) or, for third-party plugins, a legacy PawnWidgets renderer.
import { defineStore } from "pinia";
import { reactive, ref } from "vue";
import type { UiMessage } from "@/api/protocol";
import { socket } from "@/api/socket";
import { useWindows, type Anchor } from "./windows";

export interface WidgetEntry {
  id: string;
  kind: string;
  command: string;
  data: Record<string, unknown>;
  changed: Record<string, unknown> | null; // keys of the last update (null after open)
  rev: number;
}

export const useWidgets = defineStore("widgets", () => {
  const entries = reactive(new Map<string, WidgetEntry>());
  const clockSkew = ref(0); // server clock − local clock (ms), from hello.now_ms

  const now = () => Date.now() + clockSkew.value;

  function mount(msg: UiMessage) {
    const wm = useWindows();
    const entry: WidgetEntry = {
      id: msg.id,
      kind: msg.kind || "kv",
      command: msg.command || "",
      data: { ...(msg.data || {}) },
      changed: null,
      rev: 0,
    };
    entries.set(msg.id, entry);
    wm.open({
      id: msg.id,
      kind: entry.kind,
      title: msg.title || entry.kind.toUpperCase(),
      anchor: (msg.anchor as Anchor) || "tr",
      w: 300,
      content: { type: "widget", widgetId: msg.id },
    });
    wm.onClose(msg.id, (reason) => {
      entries.delete(msg.id);
      if (reason === "user") action(msg.id, "close");
    });
  }

  function handle(msg: UiMessage) {
    const wm = useWindows();
    const entry = entries.get(msg.id);
    if (msg.op === "open") {
      if (entry) {
        entry.data = { ...(msg.data || {}) };
        entry.changed = { ...entry.data };
        entry.rev++;
        if (msg.title) wm.setTitle(msg.id, msg.title);
      } else {
        mount(msg);
      }
    } else if (msg.op === "update" && entry) {
      Object.assign(entry.data, msg.data || {});
      entry.changed = { ...(msg.data || {}) };
      entry.rev++;
      if (msg.title) wm.setTitle(msg.id, msg.title);
    } else if (msg.op === "close" && entry) {
      wm.close(msg.id, "server");
    }
  }

  /** hello.ui: reopen the server's windows, close the ones that are gone. */
  function replay(list: UiMessage[]) {
    const wm = useWindows();
    const ids = new Set(list.map((m) => m.id));
    for (const id of [...entries.keys()]) if (!ids.has(id)) wm.close(id, "server");
    for (const m of list) handle({ ...m, op: "open" });
  }

  function action(id: string, name: string, data: Record<string, unknown> = {}) {
    socket.send({ type: "ui_action", id, action: name, data });
  }

  return { entries, clockSkew, now, handle, replay, action };
});
