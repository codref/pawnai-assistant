<script setup lang="ts">
// Calls plugin: the briefing before a planned call (countdown, people, prep, Join / Record).
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { personName, untilStart, type CallBrief } from "@/lib/callBrief";
import { renderMarkdown } from "@/lib/markdown";
import { rememberedSink } from "@/lib/recStart";
import { onSecond } from "@/lib/ticker";
import { useRecorder } from "@/stores/recorder";
import type { WidgetProps } from "./types";

const props = defineProps<WidgetProps>();
const d = computed(() => props.entry.data as unknown as CallBrief);
const rec = useRecorder();
const now = ref(props.api.now());
onBeforeUnmount(onSecond(() => (now.value = props.api.now())));

const when = computed(() => untilStart(d.value.start_ms, now.value));
const clock = computed(() => new Date(d.value.start_ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }));
const people = computed(() => (d.value.attendees ?? []).map(personName).join(", "));
const open = ref(false);
const starting = ref(false);
const recordLabel = computed(() => {
  if (d.value.session) return "● Linked";
  return rec.recording ? "Link this recording" : starting.value ? "Starting…" : "● Record";
});

watch(when, (t) => props.api.setStatus(t.toUpperCase()), { immediate: true });
watch(() => props.entry.rev, () => (starting.value = false));

function join() {
  window.open(d.value.join_url, "_blank", "noopener");
}
function record() {
  starting.value = true;
  props.api.action("record", { sink: rememberedSink() });
}
function prep() {
  open.value = !open.value;
  if (open.value && !d.value.prep) props.api.action("prep");
}
</script>

<template>
  <div class="cb">
    <div>
      <div class="cb-title">{{ d.title }}</div>
      <div class="cb-when"><b>{{ clock }}</b> {{ when }}</div>
      <div v-if="people" class="cb-dim">{{ people }}</div>
    </div>
    <ul v-if="d.topics?.length" class="cb-topics" aria-label="Topics">
      <li v-for="t in d.topics" :key="t">{{ t }}</li>
    </ul>
    <section v-if="d.commitments?.length">
      <h3>Still open</h3>
      <ul class="cb-open">
        <li v-for="c in d.commitments" :key="c">{{ c }}</li>
      </ul>
    </section>
    <p v-if="d.error" class="cb-warn" role="alert">{{ d.error }}</p>
    <div class="cb-ctl">
      <button v-if="d.join_url" type="button" class="hud-btn" @click="join">Join</button>
      <button type="button" class="hud-btn rec" :disabled="!!d.session || starting" :title="d.session || undefined" @click="record">{{ recordLabel }}</button>
      <button type="button" class="hud-btn" :aria-pressed="open" @click="prep">Full prep</button>
      <button type="button" class="hud-btn" @click="api.action('snooze')">Snooze 5 min</button>
    </div>
    <!-- eslint-disable-next-line vue/no-v-html -- renderMarkdown escapes everything first -->
    <div v-if="open && d.prep" class="cb-prep" v-html="renderMarkdown(d.prep)" />
    <p v-else-if="open && d.prep_state === 'writing'" class="cb-dim">Writing the prep. It appears here when it is ready.</p>
    <p v-else-if="open && d.prep_state === 'failed'" class="cb-warn">No prep for this call. Try again in a moment.</p>
  </div>
</template>

<style scoped>
.cb {
  display: grid;
  gap: 0.6rem;
}
.cb p,
.cb h3 {
  margin: 0;
}
.cb-title {
  font-size: 1.1rem;
  line-height: 1.25;
  overflow-wrap: anywhere;
}
.cb-when {
  color: var(--cyan);
  font-size: 0.85rem;
  font-variant-numeric: tabular-nums;
}
.cb-dim {
  color: var(--muted);
  font-size: 0.75rem;
}
.cb-warn {
  color: var(--amber);
  font-size: 0.75rem;
  overflow-wrap: anywhere;
}
.cb-topics,
.cb-open {
  list-style: none;
  margin: 0;
  padding: 0;
}
.cb-topics {
  display: flex;
  flex-wrap: wrap;
  gap: 0.3rem;
}
.cb-topics li {
  padding: 0.1rem 0.45rem;
  border: 1px solid var(--line);
  background: var(--well);
  color: var(--cyan);
  font-size: 0.7rem;
}
.cb h3 {
  color: var(--amber);
  font-size: 0.68rem;
  line-height: 1.3;
  letter-spacing: 0.12em;
  text-transform: uppercase;
}
.cb-open li {
  margin-top: 0.3rem;
  padding: 0.15rem 0 0.15rem 0.6rem;
  border-left: 2px solid var(--amber);
  font-size: 0.8rem;
  line-height: 1.35;
  overflow-wrap: anywhere;
}
.cb-prep {
  max-height: 20rem;
  overflow-y: auto;
  padding: 0.5rem 0.6rem;
  border: 1px solid var(--line);
  background: var(--well);
  font-size: 0.82rem;
  line-height: 1.45;
  overflow-wrap: anywhere;
}
.cb-prep :deep(:is(h1, h2, h3, h4, h5, h6)) {
  margin: 0.5rem 0 0.2rem;
  font-size: 0.85rem;
  line-height: 1.3;
  color: var(--cyan);
}
.cb-prep :deep(ul),
.cb-prep :deep(ol) {
  margin: 0.2rem 0;
  padding-left: 1.1rem;
}
.cb-ctl {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
}
</style>
