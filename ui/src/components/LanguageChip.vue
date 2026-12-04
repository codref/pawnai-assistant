<script setup lang="ts">
// Mast language chip: the language PAWN is answering in, whether it picks it
// per utterance (AUTO) or is locked (🔒), and — in auto — what it last heard
// when it kept the previous language. Click: Auto or lock one language.
import { computed, ref } from "vue";
import { langName, useLanguage } from "@/stores/language";

const lang = useLanguage();
const menu = ref(false);

const s = computed(() => lang.state);
const title = computed(() => {
  const st = s.value;
  if (!st) return "";
  if (!lang.steerable) return `Single language (${langName(st.current)}). Add languages.allowed: [it, en] to the config to switch.`;
  const head = lang.locked
    ? `Locked to ${langName(st.current)}: every utterance is decoded and answered in it.`
    : `Automatic: PAWN detects the language of each utterance among ${st.allowed.map(langName).join(", ")}.`;
  const heard = st.detected ? ` Last heard: ${langName(st.detected)} (${Math.round(st.prob * 100)}%).` : "";
  return head + heard + " Click to change.";
});

function pick(mode: string) {
  lang.set(mode);
  menu.value = false;
}
</script>

<template>
  <button
    v-if="s"
    type="button"
    class="hud-chip lang"
    :class="{ locked: lang.locked, single: !lang.steerable }"
    :title="title"
    aria-haspopup="menu"
    :aria-expanded="menu"
    @click="menu = !menu"
  >
    <span class="code">{{ s.current.toUpperCase() }}</span>
    <span class="mode">{{ !lang.steerable ? "ONLY" : lang.locked ? "🔒" : "AUTO" }}</span>
    <span v-if="lang.kept && s.detected" class="heard">{{ s.detected.toUpperCase() }}?</span>
    <q-menu v-model="menu" no-parent-event anchor="bottom right" self="top right" :offset="[0, 6]" class="lang-menu">
      <p v-if="!lang.steerable" class="lang-heard lang-single">
        Only {{ langName(s.current) }} is enabled. To switch languages, add to the config and restart:<br />
        <code>languages:<br />&nbsp;&nbsp;allowed: [it, en]</code>
      </p>
      <ul v-else role="menu" class="lang-list">
        <li role="none">
          <button type="button" role="menuitemradio" :aria-checked="!lang.locked" @click="pick('auto')">
            <span class="mark">{{ lang.locked ? "" : "●" }}</span>
            <span>Auto</span>
            <small>detect each utterance</small>
          </button>
        </li>
        <li v-for="code in s.allowed" :key="code" role="none">
          <button
            type="button"
            role="menuitemradio"
            :aria-checked="lang.locked && s.mode === code"
            @click="pick(code)"
          >
            <span class="mark">{{ lang.locked && s.mode === code ? "●" : "" }}</span>
            <span>{{ langName(code) }}</span>
            <small>{{ code.toUpperCase() }} · lock</small>
          </button>
        </li>
      </ul>
      <p v-if="s.detected" class="lang-heard">
        last heard {{ s.detected.toUpperCase() }} · {{ Math.round(s.prob * 100) }}%<template v-if="lang.kept">
          → kept {{ s.current.toUpperCase() }}</template>
      </p>
    </q-menu>
  </button>
</template>

<style scoped>
.lang {
  font: inherit;
  font-size: 0.85rem;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 0.45rem;
  color: var(--cyan);
}
.lang:hover,
.lang:focus-visible {
  border-color: var(--cyan);
  outline: none;
}
.lang.locked {
  border-color: var(--amber);
  color: var(--amber);
}
.code {
  font-family: var(--font-display);
  letter-spacing: 0.15em;
}
.mode {
  font-size: 0.68rem;
  letter-spacing: 0.1em;
  color: var(--muted);
}
.locked .mode {
  color: inherit;
}
.single {
  color: var(--muted);
  border-style: dashed;
}
.heard {
  font-size: 0.68rem;
  padding: 0 0.3rem;
  border: 1px dashed var(--muted);
  color: var(--muted);
}
</style>

<style>
/* q-menu content is teleported: unscoped, prefixed. */
.lang-menu {
  background: var(--well);
  border: 1px solid var(--cyan-dim);
  color: var(--text);
  font-family: var(--font-mono);
  min-width: 14rem;
}
.lang-menu .lang-list {
  list-style: none;
  margin: 0;
  padding: 0.3rem 0;
}
.lang-menu .lang-list button {
  all: unset;
  box-sizing: border-box;
  width: 100%;
  display: grid;
  grid-template-columns: 1rem 1fr auto;
  align-items: baseline;
  gap: 0.5rem;
  padding: 0.4rem 0.8rem;
  cursor: pointer;
}
.lang-menu .lang-list button:hover,
.lang-menu .lang-list button:focus-visible {
  background: #0d2630;
  color: var(--cyan);
}
.lang-menu .lang-list button[aria-checked="true"] {
  color: var(--cyan);
}
.lang-menu .mark {
  color: var(--cyan);
  font-size: 0.7rem;
}
.lang-menu small {
  color: var(--muted);
  font-size: 0.7rem;
  letter-spacing: 0.05em;
}
.lang-menu .lang-single {
  border-top: 0;
  padding-top: 0.6rem;
  max-width: 18rem;
  line-height: 1.5;
}
.lang-menu code {
  color: var(--cyan);
}
.lang-menu .lang-heard {
  margin: 0;
  padding: 0.35rem 0.8rem 0.5rem;
  border-top: 1px solid var(--line);
  color: var(--muted);
  font-size: 0.72rem;
}
</style>
