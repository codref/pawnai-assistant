<script setup lang="ts">
// Ambient recording: opens when a conversation is promoted (rename / discard
// before it is uploaded), and lists conversations kept for review (promote / delete).
import { computed, ref, watch } from "vue";
import type { AmbientCandidate } from "@/api/settings";
import type { AmbientStatus } from "@/stores/recorder";
import type { WidgetProps } from "./types";

const props = defineProps<WidgetProps>();
const d = computed(() => props.entry.data as unknown as AmbientStatus & { focus?: AmbientCandidate | null });
const focus = computed(() => d.value.focus ?? d.value.current ?? null);
const kept = computed(() => (d.value.kept ?? []).filter((c) => c.id !== focus.value?.id));
const name = ref("");
const editing = ref(false);

watch(
  () => focus.value?.label,
  (label) => {
    if (!editing.value) name.value = label ?? "";
  },
  { immediate: true },
);

const STATE: Record<string, string> = {
  listening: "LISTENING",
  checking: "CHECKING",
  promoted: "RECORDING",
  published: "SAVED",
  rejected: "NOT KEPT",
  undecided: "REVIEW",
  failed: "UPLOAD FAILED",
  discarded: "DISCARDED",
};
const stateOf = (c: AmbientCandidate) => STATE[c.state] ?? c.state.toUpperCase();
const mins = (s: number) => (s >= 60 ? `${Math.round(s / 60)} min` : `${Math.round(s)} s`);
const when = (iso?: string | null) =>
  iso ? new Date(iso).toLocaleString(undefined, { weekday: "short", hour: "2-digit", minute: "2-digit" }) : "";
const editable = computed(() => !!focus.value && !["published", "discarded"].includes(focus.value.state));

watch(
  () => focus.value?.state,
  (s) => props.api.setStatus(s ? (STATE[s] ?? s.toUpperCase()) : "IDLE"),
  { immediate: true },
);

function rename() {
  const label = name.value.trim();
  editing.value = false;
  if (!focus.value || !label || label === focus.value.label) return;
  props.api.action("ambient_rename", { id: focus.value.id, label });
}
</script>

<template>
  <div class="aw">
    <template v-if="focus">
      <div class="aw-head">
        <span class="aw-state" :data-state="focus.state">{{ stateOf(focus) }}</span>
        <span class="aw-title">{{ focus.title || "Conversation" }}</span>
      </div>
      <div class="aw-meta">
        {{ when(focus.started_at) }} · {{ mins(focus.speech_s) }} speech
        <template v-if="focus.reason"> · {{ focus.reason }}</template>
      </div>
      <form v-if="editable" class="aw-name" @submit.prevent="rename">
        <input
          v-model="name"
          class="hud-input"
          aria-label="Session name"
          maxlength="80"
          @focus="editing = true"
          @blur="rename"
        />
        <button type="submit" class="hud-btn" :disabled="!name.trim() || name.trim() === focus.label">Rename</button>
      </form>
      <div v-else class="aw-label">{{ focus.label }}</div>
      <div class="aw-ctl">
        <button
          v-if="['rejected', 'undecided', 'failed', 'listening', 'checking'].includes(focus.state)"
          type="button"
          class="hud-btn"
          @click="api.action('ambient_promote', { id: focus.id, label: name.trim() || undefined })"
        >
          Keep
        </button>
        <button v-if="editable" type="button" class="hud-btn rec" @click="api.action('ambient_discard', { id: focus.id })">
          Discard
        </button>
        <button type="button" class="hud-btn" @click="api.close()">Close</button>
      </div>
      <div v-if="focus.error" class="aw-err">{{ focus.error }}</div>
    </template>
    <div v-else class="aw-meta">{{ d.enabled ? "Listening for conversations." : "Ambient recording is off." }}</div>

    <details v-if="kept.length" class="aw-kept">
      <summary>{{ kept.length }} kept for review</summary>
      <ul>
        <li v-for="c in kept" :key="c.id">
          <span class="aw-k-meta">
            <b>{{ c.title || c.label || c.id }}</b>
            <small>{{ when(c.started_at) }} · {{ mins(c.speech_s) }} · {{ c.reason || stateOf(c) }}</small>
          </span>
          <button type="button" class="hud-btn" @click="api.action('ambient_promote', { id: c.id })">Keep</button>
          <button type="button" class="hud-btn rec" @click="api.action('ambient_discard', { id: c.id })">Delete</button>
        </li>
      </ul>
    </details>
  </div>
</template>

<style scoped>
.aw {
  display: grid;
  gap: 0.5rem;
  min-width: 16rem;
}
.aw-head {
  display: flex;
  align-items: baseline;
  gap: 0.6rem;
  min-width: 0;
}
.aw-state {
  font-size: 0.62rem;
  letter-spacing: 0.12em;
  padding: 0.1rem 0.35rem;
  border: 1px solid var(--cyan);
  color: var(--cyan);
  white-space: nowrap;
}
.aw-state[data-state="promoted"] {
  border-color: var(--rec);
  color: var(--rec);
}
.aw-state[data-state="rejected"],
.aw-state[data-state="discarded"] {
  border-color: var(--line);
  color: var(--muted);
}
.aw-state[data-state="undecided"],
.aw-state[data-state="checking"] {
  border-color: var(--amber);
  color: var(--amber);
}
.aw-state[data-state="failed"] {
  border-color: var(--fault);
  color: var(--fault);
}
.aw-title {
  font-family: var(--font-display);
  font-weight: 700;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.aw-meta,
.aw-label {
  font-size: 0.7rem;
  color: var(--muted);
  letter-spacing: 0.04em;
}
.aw-name {
  display: flex;
  gap: 0.4rem;
}
.aw-name input {
  flex: 1;
  min-width: 0;
}
.aw-ctl {
  display: flex;
  gap: 0.4rem;
  justify-content: flex-end;
  flex-wrap: wrap;
}
.aw-err {
  font-size: 0.72rem;
  color: var(--fault);
}
.aw-kept summary {
  cursor: pointer;
  font-size: 0.7rem;
  color: var(--muted);
  letter-spacing: 0.08em;
}
.aw-kept ul {
  list-style: none;
  margin: 0.4rem 0 0;
  padding: 0;
  display: grid;
  gap: 0.3rem;
  max-height: 10rem;
  overflow-y: auto;
}
.aw-kept li {
  display: flex;
  gap: 0.4rem;
  align-items: center;
}
.aw-k-meta {
  flex: 1;
  min-width: 0;
  display: grid;
  font-size: 0.7rem;
}
.aw-k-meta b,
.aw-k-meta small {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.aw-k-meta small {
  color: var(--muted);
}
</style>
