<script setup lang="ts">
// Library playback (media plugin): title, collection/artist, progress, transport, volume.
import { computed, onBeforeUnmount, ref, watch } from "vue";
import type { WidgetProps } from "./types";

const props = defineProps<WidgetProps>();
interface MediaData {
  title?: string;
  artist?: string;
  collection?: string;
  kind?: string;
  position?: number;
  duration?: number;
  index?: number;
  total?: number;
  volume?: number;
  status?: string;
  ducked?: boolean;
  error?: string;
}
const d = computed(() => props.entry.data as MediaData);
const vol = ref(Number(d.value.volume ?? 70));
const dragging = ref(false);
// The server-side position arrives every few seconds; tick locally in between.
const pos = ref(Number(d.value.position ?? 0));
let volTimer: ReturnType<typeof setTimeout> | null = null;
const tick = setInterval(() => {
  if (d.value.status === "playing" && !d.value.ducked) pos.value += 1;
}, 1000);
onBeforeUnmount(() => clearInterval(tick));

watch(
  () => [d.value.position, d.value.title],
  () => (pos.value = Number(d.value.position ?? 0)),
);
watch(
  () => d.value.volume,
  (v) => {
    if (!dragging.value && v != null) vol.value = Number(v);
  },
);

const status = computed(() =>
  d.value.status === "error" ? "error" : d.value.status === "paused" ? "paused" : d.value.ducked ? "ducked" : "playing",
);
const sub = computed(() =>
  [d.value.artist, d.value.collection, d.value.kind === "article" ? "narration" : ""].filter(Boolean).join(" · "),
);
const pct = computed(() => (d.value.duration ? Math.min(100, (pos.value / d.value.duration) * 100) : 0));
watch(
  [status, () => d.value.title],
  () => props.api.setStatus(status.value === "playing" ? (d.value.title || "").toUpperCase() : status.value.toUpperCase()),
  { immediate: true },
);

function clock(s?: number): string {
  const t = Math.max(0, Math.round(s ?? 0));
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`;
}
function onVol(e: Event) {
  vol.value = Number((e.target as HTMLInputElement).value);
  if (volTimer) clearTimeout(volTimer);
  volTimer = setTimeout(() => props.api.action("set_volume", { value: vol.value }), 120);
}
</script>

<template>
  <div class="md" :data-status="status">
    <div class="md-title">{{ d.title || "—" }}</div>
    <div class="md-sub">{{ sub }}<span v-if="(d.total ?? 0) > 1"> · {{ d.index }}/{{ d.total }}</span></div>
    <div class="md-bar" aria-hidden="true"><i :style="{ width: `${pct}%` }" /></div>
    <div class="md-time">
      <span>{{ clock(pos) }}</span><span>{{ d.duration ? clock(d.duration) : "" }}</span>
    </div>
    <div class="md-ctl">
      <button type="button" class="hud-btn" aria-label="Previous" @click="api.action('prev')">⏮</button>
      <button v-if="status === 'paused'" type="button" class="hud-btn" aria-label="Play" @click="api.action('play')">▶</button>
      <button v-else type="button" class="hud-btn" aria-label="Pause" @click="api.action('pause')">⏸</button>
      <button type="button" class="hud-btn" aria-label="Next" @click="api.action('next')">⏭</button>
      <label class="md-vol">
        <span>VOL</span>
        <input type="range" min="0" max="100" step="1" :value="vol" aria-label="Playback volume" @pointerdown="dragging = true" @pointerup="dragging = false" @input="onVol" />
      </label>
      <button type="button" class="hud-btn danger" @click="api.action('stop')">STOP</button>
    </div>
    <div v-if="d.status === 'error'" class="md-err">{{ d.error || "cannot play this item" }}</div>
  </div>
</template>

<style scoped>
.md {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 0.45rem;
}
.md-title {
  color: var(--cyan);
  font-size: 0.95rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.md-sub {
  color: var(--muted);
  font-size: 0.7rem;
  letter-spacing: 0.08em;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.md-bar {
  height: 4px;
  background: var(--well);
  border: 1px solid var(--cyan-dim);
}
.md-bar i {
  display: block;
  height: 100%;
  background: var(--cyan);
  transition: width 900ms linear;
}
.md[data-status="ducked"] .md-bar i,
.md[data-status="paused"] .md-bar i {
  background: var(--think);
}
.md[data-status="error"] .md-bar i {
  background: var(--fault);
}
.md-time {
  display: flex;
  justify-content: space-between;
  font-size: 0.64rem;
  color: var(--muted);
  letter-spacing: 0.12em;
}
.md-ctl {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  flex-wrap: wrap;
}
.md-vol {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  flex: 1;
  min-width: 100px;
  font-size: 0.64rem;
  letter-spacing: 0.16em;
  color: var(--muted);
}
.md-vol input {
  flex: 1;
  min-width: 50px;
}
.md-err {
  color: var(--fault);
  font-size: 0.72rem;
}
</style>
