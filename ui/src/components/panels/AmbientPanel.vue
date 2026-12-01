<script setup lang="ts">
// AMBIENT: what the always-on listener is doing right now, and the controls to
// steer it — keep the open conversation (so the checker cannot trash it), cut it
// here and send it (jump to the next call), switch the source (call audio ↔ room
// mic), and review conversations that were not kept.
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { recorderApi, type AmbientCandidate, type AmbientSource } from "@/api/settings";
import { errorText } from "@/api/http";
import { onSecond } from "@/lib/ticker";
import { storedRef } from "@/lib/prefs";
import RecWaveform from "@/components/RecWaveform.vue";
import { useRecorder } from "@/stores/recorder";
import { useWindows } from "@/stores/windows";

const props = defineProps<{ winId: string }>();
const rec = useRecorder();
const wm = useWindows();

const amb = computed(() => rec.ambient);
const cur = computed<AmbientCandidate | null>(() => amb.value?.current ?? null);
const live = computed(() => !!cur.value && cur.value.state !== "discarded");
const kept = computed(() => amb.value?.kept ?? []);

// ------------------------------------------------------------------ live clock

const now = ref(Date.now());
const stopTick = onSecond(() => (now.value = Date.now()));
onBeforeUnmount(stopTick);

const elapsed = computed(() => {
  const c = cur.value;
  if (!c?.started_at) return 0;
  return Math.max(0, (now.value - new Date(c.started_at).getTime()) / 1000);
});
const clock = (s: number) => {
  const t = Math.floor(s);
  const h = Math.floor(t / 3600);
  const m = String(Math.floor((t % 3600) / 60)).padStart(2, "0");
  const ss = String(t % 60).padStart(2, "0");
  return h ? `${h}:${m}:${ss}` : `${m}:${ss}`;
};
const mins = (s: number) => (s >= 60 ? `${Math.round(s / 60)} min` : `${Math.round(s)} s`);
const when = (iso?: string | null) =>
  iso ? new Date(iso).toLocaleString(undefined, { weekday: "short", hour: "2-digit", minute: "2-digit" }) : "";

// ------------------------------------------------------------------ status line

const VERDICT: Record<string, string> = {
  listening: "not checked yet",
  checking: "checking…",
  promoted: "will be kept",
  undecided: "undecided — keep it?",
  rejected: "will be dropped",
  failed: "upload failed",
};

const head = computed<{ text: string; tone: string }>(() => {
  const a = amb.value;
  if (!a) return { text: "NOT CONFIGURED", tone: "dim" };
  if (a.error) return { text: "ERROR", tone: "fault" };
  if (!a.enabled) return { text: "OFF", tone: "dim" };
  if (a.paused) return { text: `PAUSED · ${a.paused}`, tone: "amber" };
  if (live.value) return { text: "● REC", tone: "rec" };
  return { text: "LISTENING", tone: "cyan" };
});
watch(
  () => head.value.text,
  (t) => wm.setSub(props.winId, t.replace("● ", "")),
  { immediate: true },
);

// ------------------------------------------------------------------ actions

const busy = ref(false);
const error = ref("");
const name = ref("");
const editing = ref(false);
const confirmDiscard = ref(false);

watch(
  () => cur.value?.id,
  () => {
    confirmDiscard.value = false;
    editing.value = false;
    name.value = cur.value?.label ?? "";
  },
  { immediate: true },
);
watch(
  () => cur.value?.label,
  (label) => {
    if (!editing.value) name.value = label ?? "";
  },
);

async function run(fn: () => Promise<unknown>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    await fn();
  } catch (e) {
    error.value = errorText(e);
  } finally {
    busy.value = false;
  }
}

const typed = () => name.value.trim() || undefined;
const canKeep = computed(() => !!cur.value && ["listening", "checking", "undecided", "rejected"].includes(cur.value.state));

function keep() {
  const c = cur.value;
  if (c) void run(() => recorderApi.candidate(c.id, "promote", typed()));
}
function cut() {
  editing.value = false;
  void run(() => recorderApi.cut(typed()));
}
function discard() {
  const c = cur.value;
  if (!c) return;
  if (!confirmDiscard.value) {
    confirmDiscard.value = true;
    return;
  }
  confirmDiscard.value = false;
  void run(() => recorderApi.candidate(c.id, "discard"));
}
function rename() {
  editing.value = false;
  const c = cur.value;
  const label = name.value.trim();
  if (!c || !label || label === c.label) return;
  void run(() => recorderApi.candidate(c.id, "rename", label));
}
function toggle(on: boolean) {
  void run(() => recorderApi.ambient(on));
}
function review(c: AmbientCandidate, action: "promote" | "discard") {
  void run(() => recorderApi.candidate(c.id, action));
}

// ------------------------------------------------------------------ input monitor

// The waveform of what ambient hears: remembered per viewer, streamed only while shown.
const wave = storedRef("pawn.ambient.wave", false);
const metering = computed(() => !!amb.value?.meter);

async function meter(on: boolean) {
  try {
    await recorderApi.meter(on);
  } catch (e) {
    error.value = errorText(e);
  }
}
function toggleWave() {
  wave.value = !wave.value;
  void meter(wave.value);
}
// Ask for the stream when shown (also after a recorder reload, which resets the meter).
watch(
  () => !!wave.value && !!amb.value && !metering.value,
  (need) => {
    if (need) void meter(true);
  },
  { immediate: true },
);
onBeforeUnmount(() => {
  if (metering.value) void meter(false);
});

// ------------------------------------------------------------------ source

const sources = ref<AmbientSource[]>([]);
const sourcesError = ref("");

async function loadSources() {
  try {
    sources.value = (await recorderApi.sources()).sources;
    sourcesError.value = "";
  } catch (e) {
    sourcesError.value = errorText(e);
  }
}
onMounted(loadSources);

const sourceOptions = computed(() => {
  const list = [...sources.value];
  const current = amb.value?.source;
  if (current && !list.some((s) => s.name === current))
    list.unshift({ name: current, description: current, kind: current.endsWith(".monitor") ? "monitor" : "mic", default: false });
  // A sink is captured through its ".monitor" source: name it after the sink, not "Monitor of …".
  const opt = (s: AmbientSource) => {
    const combined = s.name === "combined_io.monitor";
    const desc = s.description.replace(/^Monitor of\s+/i, "");
    const label = combined ? desc : s.kind === "monitor" ? `Sink · ${desc}` : `Mic · ${desc}`;
    return {
      label: `${label}${s.default ? " (default)" : ""}`,
      value: s.name,
      caption: combined
        ? "Room mic + what the speakers play"
        : s.kind === "monitor"
          ? "What this output plays: calls, media"
          : "Room microphone",
    };
  };
  return [...list.filter((s) => s.kind === "monitor").map(opt), ...list.filter((s) => s.kind === "mic").map(opt)];
});

function setSource(source: string) {
  if (!source || source === amb.value?.source) return;
  void run(() => recorderApi.setSource(source));
}
</script>

<template>
  <div class="ap">
    <div class="ap-head">
      <span class="ap-state" :data-tone="head.tone">{{ head.text }}</span>
      <span v-if="live && cur" class="ap-clock">{{ clock(elapsed) }}</span>
      <button
        v-if="amb"
        type="button"
        class="hud-btn ap-wave-btn"
        :class="{ on: wave }"
        :aria-pressed="wave"
        :title="wave ? 'Hide the input waveform' : 'Show the input waveform (what ambient hears)'"
        @click="toggleWave"
      >
        〰
      </button>
      <q-toggle
        v-if="amb"
        class="ap-toggle"
        dense
        dark
        size="sm"
        color="primary"
        :model-value="amb.enabled"
        :disable="busy"
        :title="amb.enabled ? 'Stop listening' : 'Listen and record conversations by themselves'"
        @update:model-value="toggle($event)"
      />
    </div>

    <div v-if="amb?.error" class="ap-err">{{ amb.error }}</div>

    <template v-if="wave && amb">
      <RecWaveform feed="ambient" :seconds="5" :bar="2" :color="live ? '#ff2d55' : '#3de7ff'" />
      <div v-if="!amb.enabled" class="ap-meta">Turn ambient on to see its input.</div>
    </template>

    <!-- the conversation being captured -->
    <template v-if="cur">
      <div class="ap-cur">
        <div class="ap-title">{{ cur.title || "Conversation" }}</div>
        <div class="ap-meta">
          since {{ when(cur.started_at) }} · {{ mins(cur.speech_s) }} speech ·
          <span class="ap-verdict" :data-state="cur.state">{{ VERDICT[cur.state] ?? cur.state }}</span>
        </div>
        <div v-if="cur.reason" class="ap-meta">{{ cur.reason }}</div>
      </div>
      <form v-if="cur.state !== 'discarded'" class="ap-name" @submit.prevent="rename">
        <input
          v-model="name"
          class="hud-input"
          aria-label="Session name"
          placeholder="name (optional)"
          maxlength="80"
          @focus="editing = true"
          @blur="rename"
        />
      </form>
      <div class="ap-ctl">
        <button
          v-if="canKeep"
          type="button"
          class="hud-btn"
          :disabled="busy"
          title="Keep this conversation whatever the checker says"
          @click="keep"
        >
          Keep
        </button>
        <button
          v-if="live"
          type="button"
          class="hud-btn rec"
          :disabled="busy"
          title="Close the conversation now, keep it and upload it; listening starts over"
          @click="cut"
        >
          ⇪ Cut &amp; send
        </button>
        <button
          v-if="cur.state !== 'discarded'"
          type="button"
          class="hud-btn danger"
          :disabled="busy"
          :title="confirmDiscard ? 'Delete the audio of this conversation' : 'Discard this conversation'"
          @click="discard"
          @blur="confirmDiscard = false"
        >
          {{ confirmDiscard ? "Delete audio?" : "Discard" }}
        </button>
      </div>
    </template>
    <div v-else-if="amb?.enabled && !amb.paused" class="ap-meta">Waiting for a conversation…</div>

    <!-- source -->
    <div v-if="amb" class="ap-src">
      <q-select
        dark
        dense
        outlined
        square
        emit-value
        map-options
        options-dense
        label="Listen on"
        :options="sourceOptions"
        :model-value="amb.source || ''"
        :disable="busy"
        @update:model-value="setSource(String($event ?? ''))"
        @popup-show="loadSources"
      >
        <template #option="scope">
          <q-item v-bind="scope.itemProps">
            <q-item-section>
              <q-item-label>{{ scope.opt.label }}</q-item-label>
              <q-item-label caption>{{ scope.opt.caption }}</q-item-label>
            </q-item-section>
          </q-item>
        </template>
      </q-select>
      <div class="ap-meta">
        <template v-if="sourcesError">{{ sourcesError }}</template>
        <template v-else-if="live">Switching closes and keeps the current conversation.</template>
      </div>
    </div>

    <div v-if="error" class="ap-err">{{ error }}</div>

    <details v-if="kept.length" class="ap-kept">
      <summary>{{ kept.length }} kept for review</summary>
      <ul>
        <li v-for="c in kept" :key="c.id">
          <span class="ap-k-meta">
            <b>{{ c.title || c.label || c.id }}</b>
            <small>{{ when(c.started_at) }} · {{ mins(c.speech_s) }} · {{ c.reason || VERDICT[c.state] || c.state }}</small>
          </span>
          <button type="button" class="hud-btn" :disabled="busy" @click="review(c, 'promote')">Keep</button>
          <button type="button" class="hud-btn danger" :disabled="busy" @click="review(c, 'discard')">Delete</button>
        </li>
      </ul>
    </details>
  </div>
</template>

<style scoped>
.ap {
  display: grid;
  gap: 0.55rem;
  min-width: 16rem;
}
.ap-head {
  display: flex;
  align-items: center;
  gap: 0.6rem;
}
.ap-wave-btn {
  margin-left: auto;
  padding: 0 0.45rem;
  opacity: 0.6;
}
.ap-wave-btn.on {
  opacity: 1;
  color: var(--cyan);
  border-color: var(--cyan);
}
.ap-state {
  font-size: 0.66rem;
  letter-spacing: 0.12em;
  padding: 0.12rem 0.4rem;
  border: 1px solid var(--line);
  color: var(--muted);
  white-space: nowrap;
}
.ap-state[data-tone="cyan"] {
  border-color: var(--cyan);
  color: var(--cyan);
}
.ap-state[data-tone="amber"] {
  border-color: var(--amber);
  color: var(--amber);
}
.ap-state[data-tone="fault"] {
  border-color: var(--fault);
  color: var(--fault);
}
.ap-state[data-tone="rec"] {
  border-color: var(--rec);
  color: var(--rec);
  animation: ap-pulse 1.6s ease-in-out infinite;
}
@keyframes ap-pulse {
  50% {
    opacity: 0.45;
  }
}
@media (prefers-reduced-motion: reduce) {
  .ap-state[data-tone="rec"] {
    animation: none;
  }
}
.ap-clock {
  font-family: var(--font-display);
  font-variant-numeric: tabular-nums;
  font-weight: 700;
}
.ap-cur {
  display: grid;
  gap: 0.15rem;
}
.ap-title {
  font-family: var(--font-display);
  font-weight: 700;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ap-meta {
  font-size: 0.7rem;
  color: var(--muted);
  letter-spacing: 0.04em;
}
.ap-verdict[data-state="promoted"] {
  color: var(--rec);
}
.ap-verdict[data-state="checking"],
.ap-verdict[data-state="undecided"] {
  color: var(--amber);
}
.ap-verdict[data-state="rejected"],
.ap-verdict[data-state="failed"] {
  color: var(--fault);
}
.ap-name {
  display: flex;
}
.ap-name input {
  flex: 1;
  min-width: 0;
}
.ap-ctl {
  display: flex;
  gap: 0.4rem;
  justify-content: flex-end;
  flex-wrap: wrap;
}
.ap-src {
  display: grid;
  gap: 0.25rem;
}
.ap-err {
  font-size: 0.72rem;
  color: var(--fault);
}
.ap-kept summary {
  cursor: pointer;
  font-size: 0.7rem;
  color: var(--muted);
  letter-spacing: 0.08em;
}
.ap-kept ul {
  list-style: none;
  margin: 0.4rem 0 0;
  padding: 0;
  display: grid;
  gap: 0.3rem;
  max-height: 10rem;
  overflow-y: auto;
}
.ap-kept li {
  display: flex;
  gap: 0.4rem;
  align-items: center;
}
.ap-k-meta {
  flex: 1;
  min-width: 0;
  display: grid;
  font-size: 0.7rem;
}
.ap-k-meta b,
.ap-k-meta small {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ap-k-meta small {
  color: var(--muted);
}
</style>
