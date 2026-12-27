<script setup lang="ts">
// Insights plugin: topics and cards during a recording, a recap after it.
import { computed, ref, watch } from "vue";
import { fmtClock } from "@/stores/recorder";
import { byKind, kindLabel, recapText, type InsightCard, type InsightsData } from "@/lib/insights";
import type { WidgetProps } from "./types";

const props = defineProps<WidgetProps>();
const d = computed(() => props.entry.data as unknown as InsightsData);
const recap = computed(() => d.value.state === "recap");
const paused = computed(() => d.value.state === "paused");
const busy = computed(() => d.value.state === "finishing");
const newestFirst = computed(() => [...(d.value.cards ?? [])].reverse());
const groups = computed(() => (recap.value ? byKind(d.value.cards ?? []) : []));
const copied = ref("");

watch(
  () => d.value.state,
  (s) => {
    const text = { starting: "STARTING", listening: "LISTENING", offline: "OFFLINE", paused: "PAUSED", finishing: "FINISHING…", recap: "RECAP" };
    props.api.setStatus(text[s] ?? "");
  },
  { immediate: true },
);

async function copy(id: string, text: string) {
  try {
    await navigator.clipboard.writeText(text);
    copied.value = id;
  } catch {
    copied.value = "failed";
  }
  window.setTimeout(() => (copied.value = ""), 1500);
}
const copyLabel = (id: string) => (copied.value === id ? "Copied" : "Copy");
const act = (name: string, c: InsightCard) => props.api.action(name, { id: c.id });
</script>

<template>
  <div class="iw">
    <ul v-if="d.topics?.length" class="iw-topics" aria-label="Topics">
      <li v-for="(t, i) in d.topics" :key="t" :class="{ now: i === 0 && !recap }">{{ t }}</li>
    </ul>

    <template v-if="recap">
      <p v-if="d.summary" class="iw-summary">{{ d.summary }}</p>
      <section v-for="g in groups" :key="g.kind" :data-kind="g.kind">
        <h3>{{ g.plural }}</h3>
        <ul class="iw-list">
          <li v-for="c in g.cards" :key="c.id">{{ c.text }}<span v-if="c.pinned" class="iw-pin"> ★</span></li>
        </ul>
      </section>
      <div class="iw-foot">
        <button type="button" class="hud-btn" @click="copy('recap', recapText(d))">{{ copyLabel("recap") }}</button>
      </div>
    </template>

    <template v-else>
      <div class="iw-cards" aria-live="polite">
        <article v-for="c in newestFirst" :key="c.id" :data-kind="c.kind">
          <header>
            <b>{{ kindLabel(c.kind) }}</b><time>{{ fmtClock(c.at_s) }}</time>
          </header>
          <p :title="c.quote ? `“${c.quote}”` : undefined">{{ c.text }}</p>
          <small v-if="c.why">{{ c.why }}</small>
          <div class="iw-ctl">
            <button type="button" class="hud-btn" :disabled="c.pinned || busy" title="Save as a note of this recording" @click="act('pin', c)">
              {{ c.pinned ? "★ Saved" : "☆ Save" }}
            </button>
            <button type="button" class="hud-btn" @click="copy(c.id, c.text)">{{ copyLabel(c.id) }}</button>
            <button type="button" class="hud-btn" @click="act('dismiss', c)">Dismiss</button>
          </div>
        </article>
      </div>
      <p v-if="busy" class="iw-dim">Preparing the recap…</p>
      <p v-else-if="paused" class="iw-dim">Paused: nothing is being analysed.</p>
      <p v-else-if="!d.cards?.length" class="iw-dim">Listening. Cards appear only when something is worth it.</p>
      <p v-if="d.state === 'offline'" class="iw-warn">No insights right now, trying again. The recording is fine. ({{ d.error }})</p>
      <div v-if="!busy" class="iw-foot">
        <button type="button" class="hud-btn" :aria-pressed="paused" @click="api.action(paused ? 'resume' : 'pause')">{{ paused ? "Resume" : "Pause" }}</button>
      </div>
    </template>
    <span class="iw-sr" role="status">{{ copied === "failed" ? "Copy failed" : "" }}</span>
  </div>
</template>

<style scoped>
.iw {
  display: grid;
  gap: 0.6rem;
}
.iw p,
.iw h3 {
  margin: 0;
}
.iw-topics,
.iw-list {
  list-style: none;
  margin: 0;
  padding: 0;
}
.iw-topics {
  display: flex;
  flex-wrap: wrap;
  gap: 0.3rem;
}
.iw-topics li {
  padding: 0.1rem 0.45rem;
  border: 1px solid var(--line);
  background: var(--well);
  color: var(--muted);
  font-size: 0.7rem;
}
.iw-topics li.now {
  border-color: var(--cyan);
  color: var(--cyan);
}
.iw-cards {
  display: grid;
  gap: 0.5rem;
  max-height: 22rem;
  overflow-y: auto;
}
.iw-cards:empty {
  display: none;
}
article,
section {
  --kind: var(--cyan);
}
[data-kind="commitment"] {
  --kind: var(--amber);
}
[data-kind="affirmation"] {
  --kind: var(--speak);
}
article {
  display: grid;
  gap: 0.3rem;
  padding: 0.5rem 0.6rem;
  background: var(--well);
  border: 1px solid var(--line);
  border-left: 2px solid var(--kind);
}
article header {
  display: flex;
  justify-content: space-between;
  font-size: 0.62rem;
  letter-spacing: 0.12em;
  color: var(--kind);
}
article time {
  color: var(--muted);
}
article p {
  font-size: 0.95rem;
  line-height: 1.35;
  overflow-wrap: anywhere;
}
article small,
.iw-dim {
  color: var(--muted);
  font-size: 0.72rem;
}
.iw-warn {
  color: var(--amber);
  font-size: 0.72rem;
  overflow-wrap: anywhere;
}
.iw-ctl,
.iw-foot {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
}
.iw-foot {
  justify-content: flex-end;
}
.iw-ctl .hud-btn {
  padding-inline: 0.55rem;
  letter-spacing: 0.08em;
}
.iw-summary {
  font-size: 0.82rem;
  line-height: 1.45;
}
section h3 {
  font-size: 0.68rem;
  line-height: 1.3;
  letter-spacing: 0.12em;
  color: var(--kind);
  text-transform: uppercase;
}
.iw-list li {
  padding: 0.2rem 0 0.2rem 0.6rem;
  border-left: 2px solid var(--kind);
  margin-top: 0.3rem;
  font-size: 0.85rem;
  line-height: 1.35;
}
.iw-pin {
  color: var(--amber);
}
.iw-sr {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip-path: inset(50%);
}
</style>
