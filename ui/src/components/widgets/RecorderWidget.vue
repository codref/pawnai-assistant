<script setup lang="ts">
// Recorder plugin: the "recorder" session window (opens when a take starts).
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { onSecond } from "@/lib/ticker";
import RecWaveform from "@/components/RecWaveform.vue";
import { fmtClock, type RecStatus } from "@/stores/recorder";
import type { WidgetProps } from "./types";

const props = defineProps<WidgetProps>();
const d = computed(() => props.entry.data as unknown as RecStatus);
const note = ref("");
const receivedAt = ref(Date.now());
const now = ref(Date.now());
const stop = onSecond(() => (now.value = Date.now()));
onBeforeUnmount(stop);
watch(() => props.entry.rev, () => (receivedAt.value = Date.now()));

const elapsed = computed(() => {
  const base = d.value.elapsed_sec ?? 0;
  return d.value.recording ? base + Math.max(0, (now.value - receivedAt.value) / 1000) : base;
});
const chunks = computed(() => d.value.chunks ?? []);
const label = (s: string) =>
  ({ saving: "UPLOADING", uploaded: "UPLOADED", diarize_published: "QUEUED", saved: "SAVED", upload_failed: "FAILED" })[s] ?? s.toUpperCase();

watch(
  [() => d.value.recording, elapsed],
  () => props.api.setStatus(d.value.recording ? fmtClock(elapsed.value) : "STOPPED"),
  { immediate: true },
);

function sendNote() {
  const text = note.value.trim();
  if (!text) return;
  props.api.action("note", { text });
  note.value = "";
}
</script>

<template>
  <div class="rw" :class="{ stopped: !d.recording }">
    <div class="rw-top">
      <div class="rw-clock">{{ fmtClock(elapsed) }}</div>
      <div class="rw-meta">
        <span>{{ d.session_label || d.session_id }}</span>
        <span>{{ d.device_name }}</span>
      </div>
    </div>
    <RecWaveform :class="{ 'rw-wave-off': !d.recording }" />
    <ol class="rw-chunks" aria-label="Chunks">
      <li v-for="c in chunks" :key="c.index" :data-status="c.status">
        <b>{{ String(c.index).padStart(2, "0") }}</b><span>{{ label(c.status) }}</span>
      </li>
      <li v-if="d.recording" class="open"><b>{{ String((chunks.at(-1)?.index ?? 0) + 1).padStart(2, "0") }}</b><span>RECORDING</span></li>
    </ol>
    <form v-if="d.recording" class="rw-note" @submit.prevent="sendNote">
      <input v-model="note" class="hud-input" placeholder="note…" aria-label="Note" maxlength="500" />
      <button type="submit" class="hud-btn" :disabled="!note.trim()">Note</button>
    </form>
    <div v-if="d.recording" class="rw-ctl">
      <button v-if="d.screenshots_enabled" type="button" class="hud-btn" @click="api.action('screenshot')">Screenshot</button>
      <button type="button" class="hud-btn" @click="api.action('flush')">Flush</button>
      <button type="button" class="hud-btn rec" @click="api.action('stop')">■ Stop</button>
    </div>
    <div v-if="d.last_error" class="rw-err">{{ d.last_error }}</div>
  </div>
</template>

<style scoped>
.rw {
  display: grid;
  gap: 0.6rem;
}
.rw-top {
  display: flex;
  align-items: baseline;
  gap: 0.75rem;
}
.rw-clock {
  font-family: var(--font-display);
  font-weight: 700;
  font-size: 1.7rem;
  color: var(--rec);
  text-shadow: 0 0 14px rgba(255, 45, 85, 0.35);
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.06em;
}
.stopped .rw-clock {
  color: var(--muted);
  text-shadow: none;
}
.rw-meta {
  display: grid;
  font-size: 0.66rem;
  color: var(--muted);
  letter-spacing: 0.08em;
  min-width: 0;
}
.rw-meta span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.rw-wave-off {
  opacity: 0.4;
  filter: grayscale(1);
}
.rw-chunks {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(5.5rem, 1fr));
  gap: 0.3rem;
  max-height: 7.5rem;
  overflow-y: auto;
}
.rw-chunks li {
  display: flex;
  gap: 0.4rem;
  font-size: 0.62rem;
  letter-spacing: 0.1em;
  padding: 0.15rem 0.35rem;
  background: var(--well);
  border: 1px solid var(--line);
  border-left: 2px solid var(--cyan);
  color: var(--cyan);
}
.rw-chunks li b {
  color: var(--text);
}
.rw-chunks li[data-status="saving"] {
  border-left-color: var(--amber);
  color: var(--amber);
}
.rw-chunks li[data-status="upload_failed"] {
  border-left-color: var(--fault);
  color: var(--fault);
}
.rw-chunks li[data-status="diarize_published"] {
  border-left-color: var(--think);
  color: var(--think);
}
.rw-chunks li.open {
  border-left-color: var(--rec);
  color: var(--rec);
}
.rw-note {
  display: flex;
  gap: 0.4rem;
}
.rw-note input {
  flex: 1;
  min-width: 0;
}
.rw-ctl {
  display: flex;
  gap: 0.4rem;
  justify-content: flex-end;
  flex-wrap: wrap;
}
.rw-err {
  font-size: 0.72rem;
  color: var(--fault);
}
</style>
