// Native widget kinds. Anything else falls back to a legacy plugin renderer, then kv.
import { defineAsyncComponent, type Component } from "vue";
import KvWidget from "./KvWidget.vue";
import TextWidget from "./TextWidget.vue";

export const nativeWidgets: Record<string, Component> = {
  kv: KvWidget,
  text: TextWidget,
  countdown: defineAsyncComponent(() => import("./CountdownWidget.vue")),
  radio: defineAsyncComponent(() => import("./RadioWidget.vue")),
  media: defineAsyncComponent(() => import("./MediaWidget.vue")),
  "pawn-chat": defineAsyncComponent(() => import("./PawnChatWidget.vue")),
  keypad: defineAsyncComponent(() => import("./KeypadWidget.vue")),
  recorder: defineAsyncComponent(() => import("./RecorderWidget.vue")),
  insights: defineAsyncComponent(() => import("./InsightsWidget.vue")),
  "call-brief": defineAsyncComponent(() => import("./CallBriefWidget.vue")),
  confirm: defineAsyncComponent(() => import("./ConfirmWidget.vue")),
};
