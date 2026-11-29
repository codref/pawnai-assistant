<script setup lang="ts">
// Radio plugin: station card, now playing, EQ, volume.
import { computed, nextTick, ref, watch } from "vue";
import type { WidgetProps } from "./types";

const props = defineProps<WidgetProps>();
const BARS = 14;
interface RadioData {
  name?: string;
  slogan?: string;
  logo?: string;
  genre?: string;
  location?: string;
  band?: string;
  frequency?: string;
  bitrate?: number;
  format?: string;
  now_playing?: string;
  volume?: number;
  status?: string;
  ducked?: boolean;
  error?: string;
}
const d = computed(() => props.entry.data as RadioData);
const hasLogo = ref(false);
const dragging = ref(false);
const vol = ref(Number(d.value.volume ?? 50));
const view = ref<HTMLElement | null>(null);
const text = ref<HTMLElement | null>(null);
const scroll = ref(false);
const shift = ref("0px");
const dur = ref("10s");
let volTimer: ReturnType<typeof setTimeout> | null = null;

const status = computed(() => (d.value.status === "error" ? "error" : d.value.ducked ? "ducked" : "live"));
const badge = computed(() => (status.value === "error" ? "OFFLINE" : status.value === "ducked" ? "DUCKED" : "● LIVE"));
const chips = computed(() =>
  [
    d.value.genre,
    d.value.location,
    [d.value.band, d.value.frequency].filter(Boolean).join(" "),
    [d.value.bitrate ? `${d.value.bitrate}k` : "", d.value.format || ""].filter(Boolean).join(" "),
  ].filter(Boolean),
);
const bars = Array.from({ length: BARS }, (_, i) => ({
  animationDelay: `${(-(i * 137) % 900) / 1000}s`,
  animationDuration: `${0.55 + ((i * 53) % 40) / 100}s`,
}));

watch(
  () => d.value.volume,
  (v) => {
    if (!dragging.value && v != null) vol.value = Number(v);
  },
);
watch(
  () => d.value.now_playing,
  async () => {
    scroll.value = false;
    await nextTick();
    const over = (text.value?.scrollWidth ?? 0) - (view.value?.clientWidth ?? 0);
    scroll.value = over > 4;
    shift.value = `${-over - 16}px`;
    dur.value = `${Math.max(6, (over + 40) / 30)}s`;
  },
  { immediate: true },
);
watch(
  [status, () => d.value.name],
  () => props.api.setStatus(status.value === "live" ? (d.value.name || "").toUpperCase() : badge.value),
  { immediate: true },
);
watch(
  () => d.value.logo,
  () => (hasLogo.value = false),
);

function onVol(e: Event) {
  vol.value = Number((e.target as HTMLInputElement).value);
  if (volTimer) clearTimeout(volTimer);
  volTimer = setTimeout(() => props.api.action("set_volume", { value: vol.value }), 120);
}
</script>

<template>
  <div class="rd" :data-status="status">
    <div class="rd-top">
      <div class="rd-logo" :class="{ 'has-img': hasLogo }">
        <img v-if="d.logo" :src="d.logo" alt="" referrerpolicy="no-referrer" decoding="async" @load="hasLogo = true" @error="hasLogo = false" />
        <span class="rd-glyph">♫</span>
      </div>
      <div class="rd-id">
        <div class="rd-name">{{ d.name || "—" }}</div>
        <div class="rd-slogan">{{ d.slogan || "" }}</div>
        <div class="rd-chips"><span v-for="c in chips" :key="c" class="rd-chip">{{ c }}</span></div>
      </div>
    </div>
    <div class="rd-np">
      <span class="rd-np-tag">NOW</span>
      <div ref="view" class="rd-np-view" :class="{ scroll }" :style="{ '--rd-shift': shift, '--rd-dur': dur }">
        <span ref="text" class="rd-np-text">{{ d.now_playing || "—" }}</span>
      </div>
    </div>
    <div class="rd-eq" aria-hidden="true"><i v-for="(b, i) in bars" :key="i" :style="b" /></div>
    <div class="rd-ctl">
      <label class="rd-vol">
        <span>VOL</span>
        <input type="range" min="0" max="100" step="1" :value="vol" aria-label="Radio volume" @pointerdown="dragging = true" @pointerup="dragging = false" @input="onVol" />
        <output>{{ vol }}</output>
      </label>
      <span class="rd-badge">{{ badge }}</span>
      <button type="button" class="hud-btn danger" @click="api.action('stop')">STOP</button>
    </div>
    <div v-if="d.status === 'error'" class="rd-err">{{ d.error || "stream lost" }}</div>
  </div>
</template>

<style scoped>
.rd {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 0.6rem;
}
.rd-top {
  display: grid;
  grid-template-columns: 64px minmax(0, 1fr);
  gap: 0.75rem;
  align-items: start;
}
.rd-logo {
  position: relative;
  width: 64px;
  height: 64px;
  background: var(--well);
  border: 1px solid var(--cyan-dim);
  clip-path: var(--chamfer-md);
  display: grid;
  place-items: center;
  overflow: hidden;
}
.rd-logo img {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: cover;
  opacity: 0;
  transition: opacity 200ms ease;
}
.rd-logo.has-img img {
  opacity: 1;
}
.rd-logo.has-img .rd-glyph {
  display: none;
}
.rd-logo::after {
  content: "";
  position: absolute;
  inset: 0;
  background: repeating-linear-gradient(to bottom, transparent 0 2px, rgba(5, 8, 12, 0.25) 2px 3px);
  pointer-events: none;
}
.rd-glyph {
  font-size: 1.8rem;
  color: var(--cyan);
}
.rd-id {
  min-width: 0;
}
.rd-name {
  font-family: var(--font-display);
  font-weight: 700;
  font-size: 0.95rem;
  letter-spacing: 0.08em;
  color: var(--cyan);
  text-shadow: 0 0 14px rgba(61, 231, 255, 0.3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.rd-slogan {
  margin-top: 0.15rem;
  font-size: 0.72rem;
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.rd-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 0.25rem;
  margin-top: 0.4rem;
}
.rd-chip {
  font-size: 0.64rem;
  letter-spacing: 0.1em;
  text-transform: uppercase;
  padding: 0.05rem 0.4rem;
  color: var(--text);
  border: 1px solid var(--line);
  background: var(--well);
}
.rd-np {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.35rem 0.5rem;
  background: var(--well);
  border: 1px solid var(--line);
  border-left: 2px solid var(--speak);
}
.rd-np-tag {
  font-size: 0.62rem;
  letter-spacing: 0.2em;
  color: var(--speak);
  flex: none;
}
.rd-np-view {
  overflow: hidden;
  white-space: nowrap;
  min-width: 0;
  flex: 1;
}
.rd-np-text {
  display: inline-block;
  font-size: 0.78rem;
}
.rd-np-view.scroll .rd-np-text {
  animation: rd-marquee var(--rd-dur, 10s) linear infinite alternate;
}
@keyframes rd-marquee {
  0%,
  12% {
    transform: translateX(0);
  }
  88%,
  100% {
    transform: translateX(var(--rd-shift, -100px));
  }
}
.rd-eq {
  display: grid;
  grid-template-columns: repeat(14, 1fr);
  align-items: end;
  gap: 3px;
  height: 28px;
}
.rd-eq i {
  height: 100%;
  background: linear-gradient(to top, var(--cyan-dim), var(--cyan));
  transform-origin: bottom;
  transform: scaleY(0.2);
  animation: rd-eq 0.7s ease-in-out infinite alternate;
  will-change: transform; /* compositor-only while the radio plays */
}
@keyframes rd-eq {
  0% {
    transform: scaleY(0.15);
  }
  45% {
    transform: scaleY(0.9);
  }
  70% {
    transform: scaleY(0.4);
  }
  100% {
    transform: scaleY(0.7);
  }
}
.rd[data-status="ducked"] .rd-eq i {
  animation-play-state: paused;
  background: linear-gradient(to top, #23414b, var(--cyan-dim));
}
.rd[data-status="error"] .rd-eq i {
  animation: none;
  transform: scaleY(0.08);
  background: var(--fault);
}
.rd-ctl {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  flex-wrap: wrap;
}
.rd-vol {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  flex: 1;
  min-width: 120px;
  font-size: 0.66rem;
  letter-spacing: 0.16em;
  color: var(--muted);
}
.rd-vol input {
  flex: 1;
  min-width: 60px;
}
.rd-vol output {
  width: 2ch;
  text-align: right;
  color: var(--cyan);
}
.rd-badge {
  font-size: 0.64rem;
  letter-spacing: 0.18em;
  color: var(--speak);
}
.rd[data-status="ducked"] .rd-badge {
  color: var(--think);
}
.rd[data-status="error"] .rd-badge,
.rd-err {
  color: var(--fault);
}
.rd-err {
  font-size: 0.72rem;
}
</style>
