<script setup lang="ts">
// REC start popover: session name (new, auto, or a past one to add a take to),
// capture source, and the combined_io mic+speaker sink controls.
import { computed, onMounted, ref } from "vue";
import {
  recorderApi,
  type CombinedAction,
  type CombinedStatus,
  type RecEvent,
  type RecStartOptions,
} from "@/api/settings";
import { useHudUi } from "@/stores/ui";
import { useRecorder } from "@/stores/recorder";
import { errorText } from "@/api/http";
import { COMBINED_MONITOR, buildSources, rememberSource, rememberedSource, toStartBody } from "@/lib/recStart";

const emit = defineEmits<{ started: []; cancel: [] }>();

const opts = ref<RecStartOptions | null>(null);
const loading = ref(true);
const loadError = ref("");
const name = ref<string | null>(null);
const typed = ref("");
const source = ref("default");
const busy = ref(false);
const sinkBusy = ref<CombinedAction | null>(null);
const error = ref("");
const sinkNote = ref("");
const event = ref<RecEvent | null>(null); // the planned call, when there is one
const forEvent = ref(false);
const rec = useRecorder();
const ambient = computed(() => rec.ambient);
const ambientBusy = ref(false);

function openAmbientWindow() {
  useHudUi().openAmbient();
  emit("cancel");
}

async function toggleAmbient(on: boolean) {
  if (ambientBusy.value) return;
  ambientBusy.value = true;
  error.value = "";
  try {
    await recorderApi.ambient(on);
  } catch (e) {
    error.value = errorText(e);
  } finally {
    ambientBusy.value = false;
  }
}

const sources = computed(() => buildSources(opts.value));
const combined = computed<CombinedStatus>(() => opts.value?.combined ?? { available: false, active: false });
const pastNames = computed(() =>
  (opts.value?.sessions ?? []).map((s) => ({
    label: s.label,
    value: s.label,
    caption: [s.started_at ? new Date(s.started_at).toLocaleString() : "", s.takes > 1 ? `${s.takes} takes` : "1 take"]
      .filter(Boolean)
      .join(" · "),
  })),
);
const attaching = computed(() => !!finalName.value && pastNames.value.some((p) => p.value === finalName.value));
const finalName = computed(() => (name.value ?? typed.value).trim());

async function load() {
  loading.value = true;
  loadError.value = "";
  try {
    opts.value = await recorderApi.options();
    source.value = rememberedSource(sources.value);
  } catch (e) {
    loadError.value = errorText(e);
  } finally {
    loading.value = false;
  }
}
onMounted(load);
// On its own: it asks pawn-server, and the form must not wait for that.
onMounted(async () => {
  try {
    event.value = (await recorderApi.event()).event;
  } catch {
    /* no suggestion */
  }
});

function pickEvent() {
  if (!event.value) return;
  forEvent.value = !forEvent.value;
  name.value = null;
  typed.value = forEvent.value ? event.value.label : "";
}

function onInput(v: string) {
  typed.value = v;
  if (name.value !== null && name.value !== v) name.value = null;
}
function onPick(v: string | null) {
  name.value = v;
  typed.value = v ?? "";
}

async function start() {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    const body = toStartBody(finalName.value, source.value);
    if (forEvent.value && event.value) body.event_id = event.value.event_id;
    await recorderApi.start(body);
    rememberSource(source.value);
    emit("started");
  } catch (e) {
    error.value = errorText(e);
  } finally {
    busy.value = false;
  }
}

async function sink(action: CombinedAction) {
  if (sinkBusy.value) return;
  sinkBusy.value = action;
  sinkNote.value = "";
  error.value = "";
  try {
    const st = await recorderApi.combined(action);
    sinkNote.value = (st.steps ?? []).join(" · ");
    await load();
    if (action === "create" || action === "recreate") source.value = `sink:${COMBINED_MONITOR}`;
  } catch (e) {
    error.value = errorText(e);
  } finally {
    sinkBusy.value = null;
  }
}
</script>

<template>
  <form class="rsp" @submit.prevent="start" @keydown.esc.stop="emit('cancel')">
    <div class="rsp-title">New take</div>

    <div v-if="loading" class="rsp-dim">loading…</div>
    <div v-else-if="loadError" class="rsp-err">{{ loadError }} <button type="button" class="hud-btn" @click="load">Retry</button></div>

    <template v-else>
      <button v-if="event" type="button" class="hud-btn rsp-event" :aria-pressed="forEvent" @click="pickEvent">
        {{ forEvent ? "✓" : "＋" }} {{ event.title }}
      </button>
      <label class="rsp-label" for="rsp-name">Session</label>
      <q-select
        for="rsp-name"
        dark
        dense
        outlined
        square
        use-input
        fill-input
        hide-selected
        clearable
        emit-value
        map-options
        input-debounce="0"
        :options="pastNames"
        :model-value="name"
        :input-value="typed"
        placeholder="auto-generated name"
        autofocus
        @input-value="onInput"
        @update:model-value="onPick"
        @keydown.enter.prevent="start"
      >
        <template #option="scope">
          <q-item v-bind="scope.itemProps" dense>
            <q-item-section>
              <q-item-label>{{ scope.opt.label }}</q-item-label>
              <q-item-label caption>{{ scope.opt.caption }}</q-item-label>
            </q-item-section>
          </q-item>
        </template>
      </q-select>
      <div class="rsp-hint">
        <template v-if="forEvent && finalName">Linked to “{{ event?.title }}” in the planner.</template>
        <template v-else-if="!finalName">Empty: a new session with a timestamp name.</template>
        <template v-else-if="attaching">Adds a take to the existing session “{{ finalName }}”.</template>
        <template v-else>New session “{{ finalName }}”.</template>
      </div>

      <label class="rsp-label" for="rsp-source">Source</label>
      <q-select
        for="rsp-source"
        v-model="source"
        dark
        dense
        outlined
        square
        emit-value
        map-options
        :options="sources"
      >
        <template #option="scope">
          <q-item-label v-if="scope.index === 0 || sources[scope.index - 1].group !== scope.opt.group" header class="rsp-group">
            {{ scope.opt.group }}
          </q-item-label>
          <q-item v-bind="scope.itemProps" dense>
            <q-item-section>
              <q-item-label>{{ scope.opt.label }}</q-item-label>
              <q-item-label caption>{{ scope.opt.caption }}</q-item-label>
            </q-item-section>
          </q-item>
        </template>
      </q-select>

      <div class="rsp-sink">
        <div class="rsp-sink-head">
          <i class="rsp-dot" :class="{ on: combined.active, off: !combined.available }" aria-hidden="true" />
          <span>combined_io</span>
          <span class="rsp-dim">
            {{ !combined.available ? "pactl not available" : combined.active ? `active · ${combined.loopbacks?.length ?? 0} loopbacks` : "not loaded" }}
          </span>
        </div>
        <div class="rsp-sink-ctl">
          <button v-if="!combined.active" type="button" class="hud-btn" :disabled="!combined.available || !!sinkBusy || opts?.recording" @click="sink('create')">
            {{ sinkBusy === "create" ? "…" : "Create" }}
          </button>
          <button v-else type="button" class="hud-btn" :disabled="!!sinkBusy || opts?.recording" @click="sink('recreate')">
            {{ sinkBusy === "recreate" ? "…" : "Recreate" }}
          </button>
          <button type="button" class="hud-btn danger" :disabled="!combined.active || !!sinkBusy || opts?.recording" @click="sink('remove')">
            {{ sinkBusy === "remove" ? "…" : "Unload" }}
          </button>
          <q-toggle
            dense
            dark
            size="sm"
            color="primary"
            :model-value="!!combined.persisted"
            :disable="!combined.available || !!sinkBusy"
            label="Persist"
            :title="`Keep it across PulseAudio restarts (${combined.config_file ?? '~/.config/pulse/default.pa'})`"
            @update:model-value="sink($event ? 'persist' : 'unpersist')"
          />
        </div>
        <div v-if="sinkNote" class="rsp-dim rsp-note">{{ sinkNote }}</div>
      </div>

      <div v-if="ambient" class="rsp-sink rsp-amb">
        <div class="rsp-sink-head">
          <q-toggle
            dense
            dark
            size="sm"
            color="primary"
            :model-value="ambient.enabled"
            :disable="ambientBusy"
            label="Ambient"
            title="Listen all the time and record conversations by themselves (no item extraction)"
            @update:model-value="toggleAmbient($event)"
          />
          <span class="rsp-dim">
            <template v-if="ambient.error">{{ ambient.error }}</template>
            <template v-else-if="!ambient.enabled">off</template>
            <template v-else-if="ambient.paused">paused ({{ ambient.paused }})</template>
            <template v-else-if="ambient.current">{{ ambient.current.state }} · {{ ambient.current.title || "conversation" }}</template>
            <template v-else>listening</template>
          </span>
          <button type="button" class="hud-btn rsp-amb-open" title="Live state, keep / cut & send, source" @click="openAmbientWindow">
            Window
          </button>
        </div>
        <div v-if="ambient.kept.length" class="rsp-dim rsp-note">
          {{ ambient.kept.length }} conversation{{ ambient.kept.length > 1 ? "s" : "" }} to review in the transcript
        </div>
      </div>
    </template>

    <div v-if="error" class="rsp-err">{{ error }}</div>
    <div class="rsp-ctl">
      <button type="button" class="hud-btn" @click="emit('cancel')">Cancel</button>
      <button type="submit" class="hud-btn rec" :disabled="busy || loading || !!loadError">{{ busy ? "Starting…" : "● Start" }}</button>
    </div>
  </form>
</template>

<style scoped>
.rsp {
  display: grid;
  gap: 0.4rem;
  padding: 0.8rem;
  width: min(22rem, calc(100vw - 2rem));
  background: var(--panel);
  color: var(--text);
  font-family: var(--font-mono);
  font-size: 0.85rem;
}
.rsp-title {
  font-family: var(--font-display);
  letter-spacing: 0.08em;
  color: var(--rec);
  margin-bottom: 0.2rem;
}
.rsp-event {
  text-align: left;
  letter-spacing: 0.04em;
  overflow-wrap: anywhere;
}
.rsp-label {
  color: var(--muted);
  font-size: 0.75rem;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  margin-top: 0.3rem;
}
.rsp-hint,
.rsp-dim {
  color: var(--muted);
  font-size: 0.75rem;
}
.rsp-group {
  color: var(--cyan);
  padding: 0.4rem 0.8rem 0.1rem;
  font-size: 0.7rem;
  text-transform: uppercase;
}
.rsp-sink {
  display: grid;
  gap: 0.35rem;
  margin-top: 0.4rem;
  padding: 0.5rem;
  border: 1px solid var(--line);
}
.rsp-sink-head {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}
.rsp-amb-open {
  margin-left: auto;
}
.rsp-sink-ctl {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.4rem;
}
.rsp-note {
  overflow-wrap: anywhere;
}
.rsp-dot {
  width: 0.55rem;
  height: 0.55rem;
  border-radius: 50%;
  border: 1px solid var(--muted);
}
.rsp-dot.on {
  background: var(--cyan);
  border-color: var(--cyan);
  box-shadow: 0 0 6px var(--cyan);
}
.rsp-dot.off {
  border-color: var(--fault);
}
.rsp-err {
  color: var(--fault);
  overflow-wrap: anywhere;
}
.rsp-ctl {
  display: flex;
  justify-content: flex-end;
  gap: 0.5rem;
  margin-top: 0.4rem;
}
</style>
