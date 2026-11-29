<script setup lang="ts">
// Timer plugin: "countdown". Ticks from the server's due_at_ms on the shared 1 Hz ticker.
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { onSecond } from "@/lib/ticker";
import type { WidgetProps } from "./types";

const props = defineProps<WidgetProps>();
const SEGMENTS = 24;
const now = ref(props.api.now());
const stop = onSecond(() => (now.value = props.api.now()));
onBeforeUnmount(stop);

const d = computed(() => props.entry.data as { due_at_ms?: number; total_s?: number; state?: string; label?: string });
const expired = computed(() => d.value.state === "expired");
const left = computed(() => (expired.value ? 0 : Math.max(0, (d.value.due_at_ms ?? 0) - now.value)));
const lit = computed(() => Math.ceil((left.value / Math.max(1000, (d.value.total_s || 1) * 1000)) * SEGMENTS));
const low = computed(() => left.value > 0 && left.value <= 10_000);

function fmt(ms: number) {
  const total = Math.max(0, Math.ceil(ms / 1000));
  const h = Math.floor(total / 3600);
  const mm = String(Math.floor((total % 3600) / 60)).padStart(2, "0");
  const ss = String(total % 60).padStart(2, "0");
  return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}
const digits = computed(() => fmt(left.value));

watch(
  [digits, expired],
  () => props.api.setStatus(expired.value ? "EXPIRED" : digits.value),
  { immediate: true },
);
watch(expired, (e) => e && props.api.flash(), { immediate: true });
</script>

<template>
  <div class="cd" :class="{ low, expired }">
    <div class="cd-digits" role="timer" aria-live="off">{{ digits }}</div>
    <div class="cd-label">{{ d.label || "" }}</div>
    <div class="cd-bar" aria-hidden="true">
      <i v-for="i in SEGMENTS" :key="i" :class="{ on: i <= lit }" />
    </div>
    <div class="cd-foot">
      <span class="cd-state">{{ expired ? "EXPIRED" : "RUNNING" }}</span>
      <button type="button" class="hud-btn danger" @click="api.action('cancel')">{{ expired ? "DISMISS" : "CANCEL" }}</button>
    </div>
  </div>
</template>

<style scoped>
.cd {
  display: grid;
  gap: 0.45rem;
}
.cd-digits {
  font-family: var(--font-display);
  font-weight: 700;
  font-size: clamp(2rem, 4.2vw, 2.8rem);
  letter-spacing: 0.08em;
  color: var(--cyan);
  text-shadow: 0 0 18px rgba(61, 231, 255, 0.35);
  font-variant-numeric: tabular-nums;
  line-height: 1;
}
.cd-label {
  font-size: 0.72rem;
  letter-spacing: 0.14em;
  color: var(--muted);
  text-transform: uppercase;
}
.cd-bar {
  display: grid;
  grid-template-columns: repeat(24, 1fr);
  gap: 2px;
  height: 8px;
}
.cd-bar i {
  background: #0d2630;
  transform: skewX(-20deg);
}
.cd-bar i.on {
  background: var(--cyan);
  box-shadow: 0 0 6px rgba(61, 231, 255, 0.5);
}
.cd-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 0.2rem;
}
.cd-state {
  font-size: 0.68rem;
  letter-spacing: 0.2em;
  color: var(--speak);
}
.low .cd-digits,
.expired .cd-digits {
  color: var(--amber);
  text-shadow: 0 0 18px rgba(255, 176, 32, 0.4);
}
.low .cd-bar i.on {
  background: var(--amber);
  box-shadow: 0 0 6px rgba(255, 176, 32, 0.5);
}
.expired .cd-digits {
  animation: pulse 0.6s ease-in-out infinite;
}
.expired .cd-state {
  color: var(--amber);
}
</style>
