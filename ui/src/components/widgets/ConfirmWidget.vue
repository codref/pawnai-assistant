<script setup lang="ts">
// Browse plugin: "confirm" prompt (Allow / Allow on this site / Deny). The server
// denies by itself at expires_at; the countdown only shows how long is left.
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { onSecond } from "@/lib/ticker";
import type { WidgetProps } from "./types";

interface Button {
  action: string;
  label: string;
  kind?: string;
}

const props = defineProps<WidgetProps>();
const d = computed(
  () =>
    props.entry.data as {
      question?: string;
      rows?: Record<string, string>;
      steps?: string[];
      warn?: boolean;
      buttons?: Button[];
      expires_at?: number;
    },
);
const now = ref(props.api.now());
const stop = onSecond(() => (now.value = props.api.now()));
onBeforeUnmount(stop);
const left = computed(() => Math.max(0, Math.ceil(((d.value.expires_at ?? 0) - now.value) / 1000)));
const answered = ref(false);
const buttons = computed<Button[]>(() =>
  d.value.buttons?.length
    ? d.value.buttons
    : [
        { action: "allow", label: "Allow" },
        { action: "deny", label: "Deny", kind: "deny" },
      ],
);

watch(left, (s) => props.api.setStatus(answered.value ? "SENT" : `${s}s`), { immediate: true });

function answer(action: string) {
  if (answered.value) return;
  answered.value = true;
  props.api.action(action);
}
</script>

<template>
  <div class="cf" :class="{ warn: d.warn }">
    <p class="cf-q">{{ d.question || "Pawn asks for permission" }}</p>
    <dl v-if="d.rows" class="cf-rows">
      <template v-for="(v, k) in d.rows" :key="k">
        <dt>{{ k }}</dt>
        <dd>{{ v }}</dd>
      </template>
    </dl>
    <ol v-if="d.steps?.length" class="cf-steps">
      <li v-for="(s, i) in d.steps" :key="i">{{ s }}</li>
    </ol>
    <div class="cf-btns">
      <button
        v-for="b in buttons"
        :key="b.action"
        type="button"
        class="hud-btn"
        :class="{ danger: b.kind === 'deny' }"
        :disabled="answered"
        @click="answer(b.action)"
      >
        {{ b.label }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.cf {
  display: grid;
  gap: 0.6rem;
  max-width: 26rem;
}
.cf-q {
  margin: 0;
  font-size: 0.86rem;
  color: var(--cyan);
}
.warn .cf-q {
  color: var(--fault);
}
.cf-rows {
  display: grid;
  grid-template-columns: max-content 1fr;
  gap: 0.2rem 0.7rem;
  margin: 0;
  font-size: 0.74rem;
}
.cf-rows dt {
  color: var(--muted);
  text-transform: uppercase;
  letter-spacing: 0.14em;
}
.cf-rows dd {
  margin: 0;
  word-break: break-word;
}
.cf-steps {
  margin: 0;
  padding-left: 1.2rem;
  font-size: 0.72rem;
  max-height: 10rem;
  overflow: auto;
}
.cf-btns {
  display: flex;
  flex-wrap: wrap;
  gap: 0.45rem;
}
</style>
