<script setup lang="ts">
// Live waveform of what the recorder is capturing: mirrored bars of the input
// envelope scrolling right-to-left. The recorder hands peaks over in ~1 s bursts
// (its audio blocks are 1 s), so a playhead trails the newest peak and advances
// at real time: a smooth scroll instead of a jump per burst. Redraws only while
// recording and the page is visible.
import { onBeforeUnmount, onMounted, ref, watch } from "vue";
import { pageHidden } from "@/lib/visibility";
import { PEAKS_PER_SEC, useRecorder } from "@/stores/recorder";

const props = withDefaults(defineProps<{ seconds?: number; bar?: number }>(), { seconds: 6, bar: 3 });
const rec = useRecorder();
const canvas = ref<HTMLCanvasElement | null>(null);
const MAX_LAG = 1.6 * PEAKS_PER_SEC; // never trail the newest peak by more than this
let head = 0; // playhead, in peaks since the take started (fractional)
let last = 0;
let raf = 0;

/** Linear peak → bar height 0..1 on a -60..0 dBFS scale (speech stays visible). */
function height(p: number) {
  if (p <= 0) return 0;
  return Math.max(0, Math.min(1, (20 * Math.log10(p) + 60) / 60));
}

function frame(t: number) {
  raf = 0;
  const c = canvas.value;
  const ctx = c?.getContext("2d");
  if (!c || !ctx) return;
  const dpr = window.devicePixelRatio || 1;
  const w = Math.round(c.clientWidth * dpr);
  const h = Math.round(c.clientHeight * dpr);
  if (c.width !== w || c.height !== h) Object.assign(c, { width: w, height: h });

  const total = rec.peakTotal;
  const dt = last ? Math.min(0.25, (t - last) / 1000) : 0;
  last = t;
  head = Math.min(total, Math.max(head + dt * PEAKS_PER_SEC, total - MAX_LAG));

  const span = props.seconds * PEAKS_PER_SEC; // peaks across the width
  const step = w / span;
  const bw = Math.max(1, Math.min(props.bar * dpr, step - dpr));
  const mid = h / 2;
  const frac = head - Math.floor(head);
  const buf = rec.peaks;
  const end = buf.length - (total - Math.floor(head)); // index in buf of the peak at the playhead

  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = "rgba(255, 45, 85, 0.22)";
  ctx.fillRect(0, mid - dpr / 2, w, dpr);
  for (let i = 0; i <= span; i++) {
    const v = buf[end - i];
    if (v === undefined) break;
    const x = w - (i + frac) * step - bw;
    if (x < -bw) break;
    const bh = Math.max(dpr, height(v) * (h - 2 * dpr));
    ctx.globalAlpha = 0.35 + 0.65 * (1 - i / span);
    ctx.fillStyle = v >= 0.98 ? "#ffb020" : "#ff2d55"; // amber when clipping
    ctx.fillRect(x, mid - bh / 2, bw, bh);
  }
  ctx.globalAlpha = 1;
  if (rec.recording && !pageHidden.value) raf = requestAnimationFrame(frame);
}

function run() {
  if (!raf && rec.recording && !pageHidden.value) {
    last = 0;
    raf = requestAnimationFrame(frame);
  }
}

watch(
  () => rec.recording,
  (on) => {
    if (on) head = rec.peakTotal;
    run();
  },
);
watch(pageHidden, run);
onMounted(() => {
  head = Math.max(0, rec.peakTotal - MAX_LAG);
  run();
  if (!rec.recording) raf = requestAnimationFrame(frame); // one static draw
});
onBeforeUnmount(() => raf && cancelAnimationFrame(raf));
</script>

<template>
  <canvas ref="canvas" class="rec-wave" role="img" aria-label="Recording input waveform" />
</template>

<style scoped>
.rec-wave {
  display: block;
  width: 100%;
  height: 2.6rem;
  background: var(--well);
  border: 1px solid var(--line);
  border-left: 2px solid var(--rec);
}
</style>
