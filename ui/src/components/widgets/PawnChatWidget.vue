<script setup lang="ts">
// Pawn plugin: "pawn-chat" conversation transcript.
import { computed, nextTick, ref, watch } from "vue";
import { renderMarkdown } from "@/lib/markdown";
import type { WidgetProps } from "./types";

const props = defineProps<WidgetProps>();
interface Turn {
  who: string;
  text: string;
  // Markdown the agent put on the screen (details, or the full text of a long answer).
  display?: string;
}
const d = computed(() => props.entry.data as { access?: string; status?: string; turns?: Turn[] });
const full = computed(() => d.value.access === "full");
const log = ref<HTMLElement | null>(null);

watch(full, (f) => props.api.setStatus(f ? "UNLOCKED" : "LOCKED"), { immediate: true });
watch(
  () => props.entry.rev,
  () => {
    if (props.entry.changed?.access === "full") props.api.flash();
  },
);
watch(
  () => d.value.turns?.length,
  async () => {
    await nextTick();
    if (log.value) log.value.scrollTop = log.value.scrollHeight;
  },
  { immediate: true },
);
</script>

<template>
  <div class="pc" :class="{ unlocked: full }">
    <div class="pc-head">
      <span class="pc-badge">{{ full ? "FULL ACCESS" : "CHAT ONLY" }}</span>
      <span class="pc-status">{{ d.status || "" }}</span>
    </div>
    <div ref="log" class="pc-log" aria-live="polite">
      <div v-for="(t, i) in d.turns || []" :key="i" class="pc-turn" :class="t.who === 'you' ? 'pc-you' : 'pc-pawn'">
        <b>{{ t.who === "you" ? "YOU" : "PAWN" }}</b>
        <div class="pc-body">
          <span>{{ t.text }}</span>
          <!-- renderMarkdown escapes all HTML before adding its own tags. -->
          <div v-if="t.display" class="pc-screen" v-html="renderMarkdown(t.display)"></div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.pc {
  display: grid;
  gap: 0.5rem;
  min-width: 260px;
}
.pc-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
}
.pc-badge {
  font-size: 0.62rem;
  letter-spacing: 0.2em;
  padding: 0.15rem 0.45rem;
  border: 1px solid var(--cyan-dim);
  color: var(--muted);
}
.unlocked .pc-badge {
  border-color: var(--amber);
  color: var(--amber);
  box-shadow: 0 0 10px rgba(255, 176, 32, 0.35);
}
.pc-status {
  font-size: 0.66rem;
  letter-spacing: 0.12em;
  color: var(--think);
  text-transform: uppercase;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 60%;
}
.pc-log {
  display: grid;
  gap: 0.35rem;
  max-height: 420px;
  overflow-y: auto;
  font-size: 0.82rem;
  line-height: 1.35;
}
.pc-turn {
  display: grid;
  grid-template-columns: 3.2rem 1fr;
  gap: 0.4rem;
}
.pc-turn b {
  font-size: 0.6rem;
  letter-spacing: 0.18em;
  padding-top: 0.15rem;
  color: var(--muted);
}
.pc-pawn span {
  color: var(--speak);
}
.pc-body {
  display: grid;
  gap: 0.3rem;
  min-width: 0;
}
.pc-screen {
  border-left: 2px solid var(--cyan-dim);
  padding-left: 0.5rem;
  color: var(--text, inherit);
  font-size: 0.78rem;
  overflow-x: auto;
}
.pc-screen :deep(p),
.pc-screen :deep(ul),
.pc-screen :deep(ol),
.pc-screen :deep(pre) {
  margin: 0 0 0.35rem;
}
.pc-screen :deep(ul),
.pc-screen :deep(ol) {
  padding-left: 1.1rem;
}
.pc-screen :deep(h3),
.pc-screen :deep(h4),
.pc-screen :deep(h5),
.pc-screen :deep(h6) {
  margin: 0.3rem 0;
  font-size: 0.78rem;
  letter-spacing: 0.08em;
  color: var(--muted);
}
.pc-screen :deep(table) {
  border-collapse: collapse;
  margin-bottom: 0.35rem;
}
.pc-screen :deep(th),
.pc-screen :deep(td) {
  border: 1px solid var(--cyan-dim);
  padding: 0.1rem 0.35rem;
  text-align: left;
}
.pc-screen :deep(code) {
  font-family: inherit;
  color: var(--amber);
}
.pc-screen :deep(a) {
  color: var(--cyan, inherit);
}
</style>
