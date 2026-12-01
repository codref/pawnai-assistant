// System panels that open as HUD windows (content: { type: "panel", panel: name }).
import { defineAsyncComponent, type Component } from "vue";

export const panels: Record<string, Component> = {
  modules: defineAsyncComponent(() => import("./ModulesPanel.vue")),
  ambient: defineAsyncComponent(() => import("./AmbientPanel.vue")),
};
