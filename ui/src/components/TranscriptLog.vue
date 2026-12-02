<script setup lang="ts">
import { useLog } from "@/stores/log";
import AmbientEntry from "@/components/AmbientEntry.vue";

const log = useLog();
</script>

<template>
  <section class="panel panel-log">
    <h2>transcript</h2>
    <ol class="log" aria-live="polite">
      <li v-for="e in log.entries" :key="e.id" :class="e.kind">
        <template v-if="e.icon">{{ e.icon }} </template>{{ e.text }}
        <span v-for="(s, i) in e.subs" :key="i" :class="s.cls">{{ s.text }}</span>
        <AmbientEntry v-if="e.ambient" :cand="e.ambient" />
      </li>
    </ol>
  </section>
</template>

<style scoped>
.panel-log {
  flex: 1;
  min-height: 8rem;
  display: flex;
  flex-direction: column;
}
.log {
  margin: 0;
  padding: 0;
  list-style: none;
  overflow: auto;
  flex: 1;
  font-size: 0.78rem;
  line-height: 1.35;
}
.log li {
  padding: 0.35rem 0;
  border-bottom: 1px solid var(--line);
  color: var(--text);
  user-select: text;
}
.log li:first-child {
  animation: fade-in 160ms ease-out;
}
.log li > span {
  display: block;
}
.meta {
  color: var(--muted);
  font-size: 0.7rem;
}
.intent {
  color: var(--think);
  font-size: 0.72rem;
}
.reply {
  color: var(--speak);
}
.barge {
  color: var(--fault);
  font-size: 0.72rem;
}
.alert {
  color: var(--amber);
}
.note,
.partial {
  color: var(--muted);
  font-style: italic;
}
.fault {
  color: var(--fault);
}
.rec {
  color: var(--rec);
}
</style>
