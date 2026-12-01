<script setup lang="ts">
// Recording around the orb: a segmented red ring (one segment per chunk of this
// take, coloured by upload state), an arc filling over the open chunk, the
// recorder's input level, a white flash per screenshot and a collapse on stop.
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { onSecond } from "@/lib/ticker";
import { useRecorder } from "@/stores/recorder";

const rec = useRecorder();
const R = 112; // ring radius in the orb's 400×400 viewBox
const C = 2 * Math.PI * R;
const SEGMENTS = 24;
const now = ref(Date.now());
let stop: (() => void) | null = null;

watch(
  () => rec.recording,
  (on) => {
    stop?.();
    stop = on ? onSecond(() => (now.value = Date.now())) : null;
  },
  { immediate: true },
);
onBeforeUnmount(() => stop?.());

const progress = computed(() => rec.chunkProgressAt(now.value));
const level = computed(() => Math.max(0, Math.min(1, (rec.levelDb + 60) / 50)));
// The ring is a clock: chunk n sits in slot n % SEGMENTS, so once a lap is full the
// open chunk wraps to the top and sweeps over the previous lap (shown dimmed).
const total = computed(() => (rec.status.chunks ?? []).length);
const openSlot = computed(() => total.value % SEGMENTS);
const lapStart = computed(() => total.value - openSlot.value);
const chunks = computed(() => {
  const all = rec.status.chunks ?? [];
  const first = Math.max(0, all.length - SEGMENTS + 1);
  return all.slice(first).map((c, i) => ({ ...c, slot: (first + i) % SEGMENTS, old: first + i < lapStart.value }));
});
const seg = C / SEGMENTS;

function colour(status: string) {
  if (status === "saving") return "var(--amber)";
  if (status === "upload_failed") return "var(--fault)";
  if (status === "diarize_published") return "var(--think)";
  return "var(--cyan)";
}
</script>

<template>
  <g v-if="rec.recording" class="rec-ring" aria-hidden="true">
    <!-- guide: the full ring, faint -->
    <circle class="guide" cx="200" cy="200" :r="R" :stroke-dasharray="`${seg - 3} 3`" />
    <!-- closed chunks of this take, then the open one filling -->
    <circle
      v-for="c in chunks"
      :key="c.index"
      class="chunk"
      cx="200"
      cy="200"
      :r="R"
      :stroke="colour(c.status)"
      :class="{ failed: c.status === 'upload_failed', old: c.old }"
      :stroke-dasharray="`${seg - 3} ${C}`"
      :stroke-dashoffset="-c.slot * seg"
    />
    <circle
      class="open"
      cx="200"
      cy="200"
      :r="R"
      :stroke-dasharray="`${Math.max(0.5, (seg - 3) * progress)} ${C}`"
      :stroke-dashoffset="-openSlot * seg"
    />
    <circle class="level" cx="200" cy="200" :r="R - 8" :style="{ transform: `scale(${0.96 + 0.05 * level})`, opacity: 0.15 + 0.5 * level }" />
    <g class="badge">
      <circle cx="200" cy="72" r="5" class="blink" />
      <text x="212" y="76">REC</text>
    </g>
  </g>
  <g v-else-if="rec.stopSeq" :key="`stop${rec.stopSeq}`" class="rec-collapse" aria-hidden="true">
    <circle cx="200" cy="200" :r="R" />
  </g>
  <circle v-if="rec.shotSeq" :key="`shot${rec.shotSeq}`" class="shot" cx="200" cy="200" r="190" aria-hidden="true" />
  <circle v-if="rec.failSeq" :key="`fail${rec.failSeq}`" class="fail" cx="200" cy="200" :r="R" aria-hidden="true" />
</template>

<style scoped>
.rec-ring circle,
.rec-collapse circle,
.shot,
.fail {
  fill: none;
  transform-box: fill-box;
  transform-origin: center;
}
.rec-ring {
  animation: fade-in 280ms steps(4, end);
}
.rec-ring > circle {
  transform: rotate(-90deg);
}
.guide {
  stroke: var(--rec);
  stroke-width: 6;
  opacity: 0.14;
}
.chunk {
  stroke-width: 6;
  opacity: 0.9;
}
/* A failed upload reads as a broken segment: thin, offset outward, magenta. */
.chunk.failed {
  stroke-width: 2;
  opacity: 1;
  transform: rotate(-90deg) scale(1.06);
}
/* Previous lap, about to be swept over by the open chunk. */
.chunk.old {
  opacity: 0.3;
}
.open {
  stroke: var(--rec);
  stroke-width: 6;
  filter: drop-shadow(0 0 4px rgba(255, 45, 85, 0.6));
}
.level {
  stroke: var(--rec);
  stroke-width: 1;
  transition: transform 300ms linear, opacity 300ms linear;
}
.badge text {
  fill: var(--rec);
  font-family: var(--font-display);
  font-size: 13px;
  letter-spacing: 0.2em;
}
.blink {
  fill: var(--rec);
  stroke: none;
  animation: blink 1s steps(2, jump-none) infinite;
}
.rec-collapse circle {
  stroke: var(--rec);
  stroke-width: 6;
  opacity: 0;
  animation: rec-collapse 420ms steps(6, end);
}
.shot {
  stroke: #fff;
  stroke-width: 380;
  opacity: 0;
  animation: shot 140ms ease-out;
}
.fail {
  stroke: var(--fault);
  stroke-width: 10;
  opacity: 0;
  animation: fail 360ms steps(3, end);
}
@keyframes rec-collapse {
  0% {
    opacity: 0.9;
    transform: scale(1);
  }
  100% {
    opacity: 0;
    transform: scale(0.2);
  }
}
@keyframes shot {
  0% {
    opacity: 0.55;
  }
  100% {
    opacity: 0;
  }
}
@keyframes fail {
  0%,
  66% {
    opacity: 0.9;
    transform: translateX(3px);
  }
  33% {
    transform: translateX(-3px);
  }
  100% {
    opacity: 0;
  }
}
</style>
