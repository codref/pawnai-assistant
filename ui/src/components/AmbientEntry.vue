<script setup lang="ts">
// One ambient conversation in the transcript timeline: what it is, what the
// listener thinks of it, and the decision — keep it, cut & send it, or drop it.
import { computed, ref } from "vue";
import { recorderApi, type AmbientCandidate } from "@/api/settings";
import { errorText } from "@/api/http";
import { useRecorder } from "@/stores/recorder";
import { useHudUi } from "@/stores/ui";

const props = defineProps<{ cand: AmbientCandidate }>();
const rec = useRecorder();

// The live snapshot wins over the one the log line was written with.
const isCurrent = computed(() => rec.ambient?.current?.id === props.cand.id);
const c = computed<AmbientCandidate>(
  () =>
    (isCurrent.value ? rec.ambient?.current : rec.ambient?.kept.find((k) => k.id === props.cand.id)) ?? props.cand,
);

const KEEPABLE = ["listening", "checking", "undecided", "rejected", "failed"];
const DROPPABLE = [...KEEPABLE, "promoted"];
const canKeep = computed(() => KEEPABLE.includes(c.value.state));
const canCut = computed(() => isCurrent.value && !c.value.closed && c.value.state !== "discarded");
const canDrop = computed(() => DROPPABLE.includes(c.value.state));
const waiting = computed(() => !isCurrent.value && ["undecided", "rejected", "failed"].includes(c.value.state));

const mins = (s: number) => (s >= 60 ? `${Math.round(s / 60)} min` : `${Math.round(s)} s`);
const time = (iso?: string | null) =>
  iso ? new Date(iso).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }) : "";
const meta = computed(() => {
  const x = c.value;
  const span = x.closed_at ? `${time(x.started_at)}–${time(x.closed_at)}` : `since ${time(x.started_at)}`;
  return [span, `${mins(x.speech_s)} speech`].filter(Boolean).join(" · ");
});

const busy = ref(false);
const error = ref("");
const confirmDrop = ref(false);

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

const keep = () => run(() => recorderApi.candidate(c.value.id, "promote"));
const cut = () => run(() => recorderApi.cut());
function drop() {
  if (!confirmDrop.value) {
    confirmDrop.value = true;
    return;
  }
  confirmDrop.value = false;
  void run(() => recorderApi.candidate(c.value.id, "discard"));
}
</script>

<template>
  <div class="ae" :data-state="c.state" :class="{ live: isCurrent, waiting }">
    <span class="ae-title">{{ c.title || c.label || "Conversation" }}</span>
    <span class="meta">{{ meta }}</span>
    <div v-if="canKeep || canCut || canDrop" class="ae-ctl">
      <button
        v-if="canKeep"
        type="button"
        class="hud-btn"
        :disabled="busy"
        :title="c.state === 'failed' ? 'Try the upload again' : 'Keep this conversation whatever the checker says'"
        @click="keep"
      >
        {{ c.state === "failed" ? "Retry" : "Keep" }}
      </button>
      <button
        v-if="canCut"
        type="button"
        class="hud-btn rec"
        :disabled="busy"
        title="Close the conversation now, keep it and upload it; listening starts over"
        @click="cut"
      >
        ⇪ Cut &amp; send
      </button>
      <button
        v-if="canDrop"
        type="button"
        class="hud-btn danger"
        :disabled="busy"
        :title="confirmDrop ? 'Delete the audio of this conversation' : 'Drop this conversation'"
        @click="drop"
        @blur="confirmDrop = false"
      >
        {{ confirmDrop ? "Delete audio?" : "Drop" }}
      </button>
      <button
        v-if="isCurrent"
        type="button"
        class="hud-btn ae-more"
        title="Ambient window: name, source, input waveform"
        @click="useHudUi().openAmbient()"
      >
        ⋯
      </button>
    </div>
    <span v-if="error" class="fault">{{ error }}</span>
  </div>
</template>

<style scoped>
.ae {
  display: grid;
  gap: 0.15rem;
  margin-top: 0.2rem;
  padding: 0.3rem 0.5rem;
  border-left: 2px solid var(--line);
}
.ae.live {
  border-left-color: var(--rec);
}
.ae.waiting {
  border-left-color: var(--amber);
}
.ae[data-state="published"] {
  border-left-color: var(--cyan-dim);
}
.ae[data-state="discarded"] {
  opacity: 0.55;
}
.ae-title {
  font-family: var(--font-display);
  font-weight: 700;
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.meta {
  color: var(--muted);
  font-size: 0.7rem;
}
.fault {
  color: var(--fault);
  font-size: 0.72rem;
}
.ae-ctl {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
  margin-top: 0.2rem;
}
.ae-ctl .hud-btn {
  padding: 0.25rem 0.6rem;
  font-size: 0.66rem;
  letter-spacing: 0.12em;
}
.ae-more {
  margin-left: auto;
}
</style>
