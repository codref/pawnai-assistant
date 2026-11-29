<script setup lang="ts">
// MODULES: enable/disable command plugins (persisted server-side).
import { computed, watch } from "vue";
import { useCommands, type IntentInfo } from "@/stores/commands";
import { useWindows } from "@/stores/windows";

const props = defineProps<{ winId: string }>();
const commands = useCommands();
const wm = useWindows();
const online = computed(() => commands.list.filter((c) => c.enabled).length);
watch(online, (n) => wm.setSub(props.winId, `${n}/${commands.list.length} online`), { immediate: true });
const intents = (c: { intents?: unknown[] }) => (c.intents ?? []) as IntentInfo[];
const slotList = (slots: string[]) => `{${slots.join(", ")}}`;
</script>

<template>
  <p class="mod-intro">Command modules loaded into PAWN. Disabled modules drop out of the fast-path and the intent model.</p>
  <ul class="mod-list" role="list">
    <li
      v-for="c in commands.list"
      :key="c.name"
      class="mod-item"
      :class="{ pending: commands.pending.has(c.name) }"
      :data-enabled="String(c.enabled)"
      :data-active="String(!!c.active)"
    >
      <div class="mod-head">
        <span class="mod-led" aria-hidden="true" />
        <h4 class="mod-title">{{ c.title }}</h4>
        <span class="mod-tag">{{ c.core ? "core" : c.name }}</span>
        <label class="mod-switch">
          <input
            type="checkbox"
            role="switch"
            :checked="c.enabled"
            :disabled="c.core || commands.pending.has(c.name)"
            :aria-label="`${c.title} ${c.enabled ? 'enabled' : 'disabled'}`"
            @change="commands.toggle(c.name, ($event.target as HTMLInputElement).checked)"
          />
          <span class="mod-track" />
          <span class="mod-state">{{ c.core ? "LOCKED" : c.enabled ? "ON" : "OFF" }}</span>
        </label>
      </div>
      <p class="mod-desc">{{ c.description }}</p>
      <ul class="mod-intents">
        <li v-for="i in intents(c)" :key="i.name" class="mod-intent" :title="i.description || ''">
          <span class="n">{{ i.name }}</span>
          <span v-if="i.slots?.length" class="s">{{ slotList(i.slots) }}</span>
          <span v-if="i.example" class="x">“{{ i.example }}”</span>
        </li>
      </ul>
    </li>
  </ul>
</template>

<style scoped>
.mod-intro {
  margin: 0 0 0.75rem;
  color: var(--muted);
  font-size: 0.74rem;
  line-height: 1.4;
}

.mod-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 0.55rem;
}

.mod-item {
  position: relative;
  padding: 0.6rem 0.7rem 0.65rem 0.85rem;
  background: linear-gradient(90deg, #0a1a24, #071119 60%);
  border-left: 2px solid var(--cyan-dim);
  clip-path: polygon(0 0, calc(100% - 9px) 0, 100% 9px, 100% 100%, 0 100%);
  transition: border-color 160ms ease, opacity 160ms ease;
}

.mod-item[data-enabled="true"] {
  border-left-color: var(--cyan);
}

.mod-item[data-enabled="false"] {
  opacity: 0.62;
}

.mod-item.pending {
  opacity: 0.8;
  animation: pulse 0.7s ease-in-out infinite;
}

.mod-head {
  display: flex;
  align-items: center;
  gap: 0.55rem;
}

.mod-led {
  width: 8px;
  height: 8px;
  flex: none;
  background: #23414b;
  clip-path: polygon(50% 0, 100% 50%, 50% 100%, 0 50%);
}

.mod-item[data-enabled="true"] .mod-led {
  background: var(--cyan);
  box-shadow: 0 0 8px var(--cyan);
}

.mod-item[data-active="true"] .mod-led {
  background: var(--speak);
  animation: pulse 1.2s ease-in-out infinite;
}

.mod-title {
  margin: 0;
  font-family: "Orbitron", sans-serif;
  font-size: 0.78rem;
  letter-spacing: 0.14em;
  color: var(--text);
}

.mod-tag {
  font-size: 0.66rem;
  letter-spacing: 0.12em;
  color: var(--muted);
  border: 1px solid #12303a;
  padding: 0 0.35rem;
  text-transform: uppercase;
}

.mod-switch {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 0.45rem;
  cursor: pointer;
  position: relative;
}

.mod-switch input {
  position: absolute;
  opacity: 0;
  width: 1px;
  height: 1px;
}

.mod-track {
  position: relative;
  width: 40px;
  height: 16px;
  background: #061018;
  border: 1px solid var(--cyan-dim);
  clip-path: polygon(5px 0, 100% 0, 100% calc(100% - 5px), calc(100% - 5px) 100%, 0 100%, 0 5px);
}

.mod-track::after {
  content: "";
  position: absolute;
  top: 2px;
  left: 2px;
  width: 16px;
  height: 10px;
  background: var(--muted);
  transition: transform 160ms ease, background 160ms ease;
}

.mod-switch input:checked + .mod-track {
  border-color: var(--cyan);
}

.mod-switch input:checked + .mod-track::after {
  transform: translateX(18px);
  background: var(--cyan);
  box-shadow: 0 0 8px var(--cyan);
}

.mod-switch input:focus-visible + .mod-track {
  outline: 1px solid var(--amber);
  outline-offset: 2px;
}

.mod-switch input:disabled + .mod-track {
  opacity: 0.5;
  cursor: not-allowed;
}

.mod-state {
  width: 3.4rem;
  font-size: 0.66rem;
  letter-spacing: 0.16em;
  color: var(--muted);
}

.mod-item[data-enabled="true"] .mod-state {
  color: var(--cyan);
}

.mod-desc {
  margin: 0.35rem 0 0.45rem;
  color: var(--muted);
  font-size: 0.74rem;
  line-height: 1.4;
}

.mod-intents {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-wrap: wrap;
  gap: 0.3rem;
}

.mod-intent {
  display: inline-flex;
  gap: 0.35rem;
  font-size: 0.68rem;
  padding: 0.12rem 0.45rem;
  background: #061018;
  border: 1px solid #12303a;
}

.mod-intent .n {
  color: var(--think);
}

.mod-intent .s {
  color: var(--amber);
}

.mod-intent .x {
  color: var(--muted);
}
</style>
