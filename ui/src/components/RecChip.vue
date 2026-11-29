<script setup lang="ts">
// Mast REC control: idle → a REC button that starts a take; recording → a live
// "● REC hh:mm:ss · ch NN" chip (click stops); offline → greyed "REC ⨯".
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { recorderApi } from "@/api/settings";
import { errorText } from "@/api/http";
import { onSecond } from "@/lib/ticker";
import { fmtClock, useRecorder } from "@/stores/recorder";
import { useLog } from "@/stores/log";

const rec = useRecorder();
const log = useLog();
const now = ref(Date.now());
let stopTick: (() => void) | null = null;

watch(
  () => rec.recording,
  (on) => {
    stopTick?.();
    stopTick = on ? onSecond(() => (now.value = Date.now())) : null;
    now.value = Date.now();
  },
  { immediate: true },
);
onBeforeUnmount(() => stopTick?.());

const clock = computed(() => fmtClock(rec.elapsedAt(now.value)));
const chunk = computed(() => {
  const list = rec.status.chunks ?? [];
  return String(list.length + 1).padStart(2, "0");
});

async function toggle() {
  if (rec.busy) return;
  rec.busy = true;
  try {
    await recorderApi.act(rec.recording ? "stop" : "start");
  } catch (e) {
    log.push("fault", `recorder: ${errorText(e)}`, [], "⚠");
  } finally {
    rec.busy = false;
  }
}
</script>

<template>
  <button
    v-if="!rec.status.disabled"
    type="button"
    class="hud-chip rec"
    :class="{ on: rec.recording, off: !rec.online, busy: rec.busy }"
    :disabled="!rec.online || rec.busy"
    :aria-pressed="rec.recording"
    :title="rec.online ? (rec.recording ? 'Stop recording' : 'Start recording') : 'Recorder not reachable'"
    @click="toggle"
  >
    <template v-if="!rec.online">REC ⨯</template>
    <template v-else-if="rec.recording"><i class="dot" aria-hidden="true" />REC {{ clock }} · ch {{ chunk }}</template>
    <template v-else><i class="dot idle" aria-hidden="true" />REC</template>
  </button>
</template>

<style scoped>
.rec {
  font: inherit;
  font-size: 0.85rem;
  cursor: pointer;
  color: var(--muted);
  border-color: var(--line);
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  font-variant-numeric: tabular-nums;
}
.rec:hover:not(:disabled),
.rec:focus-visible {
  color: var(--rec);
  border-color: var(--rec);
  outline: none;
}
.rec.on {
  color: var(--rec);
  border-color: var(--rec);
  box-shadow: 0 0 12px rgba(255, 45, 85, 0.25);
}
.rec.off {
  opacity: 0.6;
  cursor: not-allowed;
}
.rec.busy {
  opacity: 0.7;
}
.dot {
  width: 0.55rem;
  height: 0.55rem;
  border-radius: 50%;
  background: var(--rec);
  box-shadow: 0 0 8px var(--rec);
  animation: blink 1s steps(2, jump-none) infinite;
}
.dot.idle {
  animation: none;
  background: transparent;
  border: 1px solid currentColor;
  box-shadow: none;
}
</style>
