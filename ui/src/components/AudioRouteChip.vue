<script setup lang="ts">
// Mast audio chip: which mic + speaker PAWN uses (guessed per card from
// PipeWire). Click: pick a combo, Auto, or rescan; O cycles the combos.
// Only PAWN switches — the desktop default devices are left alone.
import { computed, ref } from "vue";
import { ROUTE_ICONS, shortLabel, useAudioRoute } from "@/stores/audioRoute";

const audio = useAudioRoute();
const menu = ref(false);

const s = computed(() => audio.state);
const shown = computed(() => audio.pending ?? audio.current);
const icon = computed(() => ROUTE_ICONS[shown.value?.kind ?? "auto"] ?? "🎚");
const title = computed(() => {
  const r = audio.current;
  const head = r
    ? `PAWN uses ${r.label}: mic ${r.source_label || r.source}, speaker ${r.sink_label || r.sink}.`
    : "Auto: PAWN follows the configured device / desktop defaults.";
  const wait = audio.pending ? ` Switching to ${audio.pending.label} when PAWN is idle.` : "";
  const err = s.value?.error ? ` Error: ${s.value.error}.` : "";
  return `${head}${wait}${err} Click to change (O cycles).`;
});

function pick(id: string) {
  audio.set(id);
  menu.value = false;
}
</script>

<template>
  <button
    v-if="s"
    type="button"
    class="hud-chip route"
    :class="{ pending: !!audio.pending, fault: !!s.error, auto: !audio.current }"
    :title="title"
    aria-haspopup="menu"
    :aria-expanded="menu"
    @click="menu = !menu"
  >
    <span class="icon" aria-hidden="true">{{ icon }}</span>
    <span class="name">{{ shortLabel(shown) }}</span>
    <span v-if="audio.pending" class="mode">…</span>
    <q-menu v-model="menu" no-parent-event anchor="bottom right" self="top right" :offset="[0, 6]" class="lang-menu route-menu">
      <ul role="menu" class="lang-list">
        <li v-for="r in audio.routes" :key="r.id" role="none">
          <button type="button" role="menuitemradio" :aria-checked="s.current === r.id" @click="pick(r.id)">
            <span class="mark">{{ s.current === r.id ? "●" : s.pending === r.id ? "…" : "" }}</span>
            <span>{{ ROUTE_ICONS[r.kind] ?? "🎚" }} {{ r.label }}</span>
            <small>{{ r.kind }}</small>
          </button>
        </li>
        <li role="none">
          <button type="button" role="menuitemradio" :aria-checked="s.current === 'auto'" @click="pick('auto')">
            <span class="mark">{{ s.current === "auto" ? "●" : "" }}</span>
            <span>↺ Auto</span>
            <small>config / desktop default</small>
          </button>
        </li>
      </ul>
      <p v-if="!audio.routes.length" class="lang-heard">No mic + speaker pair found on one card.</p>
      <p v-if="s.error" class="lang-heard route-err">{{ s.error }}</p>
      <p class="lang-heard route-foot">
        <span>only PAWN switches · <kbd>O</kbd> cycles</span>
        <button type="button" class="route-rescan" @click="audio.rescan()">Rescan</button>
      </p>
    </q-menu>
  </button>
</template>

<style scoped>
.route {
  font: inherit;
  font-size: 0.85rem;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 0.45rem;
  color: var(--cyan);
}
.route:hover,
.route:focus-visible {
  border-color: var(--cyan);
  outline: none;
}
.route.auto {
  color: var(--muted);
}
.route.pending {
  border-color: var(--amber);
  color: var(--amber);
}
.route.fault {
  border-color: var(--fault);
  color: var(--fault);
}
.icon {
  font-size: 0.8rem;
}
.name {
  font-family: var(--font-display);
  letter-spacing: 0.15em;
}
.mode {
  font-size: 0.68rem;
  color: inherit;
}
</style>

<style>
/* Reuses LanguageChip's teleported .lang-menu styles. */
.route-menu {
  min-width: 18rem;
}
.route-menu .route-err {
  color: var(--fault);
}
.route-menu .route-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.6rem;
}
.route-menu .route-rescan {
  all: unset;
  cursor: pointer;
  color: var(--cyan);
  font-size: 0.72rem;
  letter-spacing: 0.08em;
}
.route-menu .route-rescan:hover,
.route-menu .route-rescan:focus-visible {
  text-decoration: underline;
}
</style>
