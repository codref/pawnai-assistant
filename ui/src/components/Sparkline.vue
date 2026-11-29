<script setup lang="ts">
// Wake-score sparkline with the threshold line. Only mounted while the telemetry
// panel is open, and redrawn at most once per frame (sparkRev is frame-batched).
import { onMounted, ref, watch } from "vue";
import { SPARK_N, useTelemetry } from "@/stores/telemetry";

const props = defineProps<{ threshold?: number }>();
const tel = useTelemetry();
const thr = () => props.threshold ?? tel.wakeThreshold;
const canvas = ref<HTMLCanvasElement | null>(null);

function draw() {
  const c = canvas.value;
  const ctx = c?.getContext("2d");
  if (!c || !ctx) return;
  const { width: w, height: h } = c;
  ctx.clearRect(0, 0, w, h);
  ctx.strokeStyle = "#1a6a78";
  ctx.beginPath();
  const thrY = h - thr() * h;
  ctx.moveTo(0, thrY);
  ctx.lineTo(w, thrY);
  ctx.stroke();
  const s = tel.spark;
  if (s.length < 2) return;
  ctx.strokeStyle = "#3de7ff";
  ctx.beginPath();
  s.forEach((v, i) => {
    const x = (i / (SPARK_N - 1)) * w;
    const y = h - Math.max(0, Math.min(1, v)) * h;
    if (i === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.stroke();
}

watch(() => [tel.sparkRev, thr()], draw);
onMounted(draw);
</script>

<template>
  <canvas ref="canvas" class="spark" width="280" height="48" aria-label="wake score sparkline" />
</template>

<style scoped>
.spark {
  display: block;
  width: 100%;
  height: 48px;
  margin-top: 0.5rem;
  background: #041018;
  border: 1px solid var(--cyan-dim);
}
</style>
