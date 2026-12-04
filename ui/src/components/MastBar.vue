<script setup lang="ts">
import { useHudUi } from "@/stores/ui";
import AudioRouteChip from "./AudioRouteChip.vue";
import LanguageChip from "./LanguageChip.vue";
import ListenChip from "./ListenChip.vue";
import StateChip from "./StateChip.vue";

const ui = useHudUi();
</script>

<template>
  <header class="mast">
    <h1 class="brand">PAWN</h1>
    <p class="tag">assistant · hud</p>
    <nav class="mast-nav">
      <slot name="nav" />
      <button type="button" class="hud-btn" aria-haspopup="dialog" @click="ui.toggleModules()">Modules<kbd>M</kbd></button>
      <button type="button" class="hud-btn" :aria-pressed="ui.telemetry" @click="ui.toggleTelemetry()">Telemetry<kbd>D</kbd></button>
    </nav>
    <slot name="chips" />
    <ListenChip />
    <AudioRouteChip />
    <LanguageChip />
    <StateChip />
  </header>
</template>

<style scoped>
.mast {
  grid-area: mast;
  position: relative;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.75rem 1.25rem;
  border-bottom: 1px solid var(--cyan-dim);
  padding-bottom: 0.75rem;
  clip-path: polygon(0 0, 100% 0, 100% calc(100% - 8px), calc(100% - 8px) 100%, 0 100%);
}
/* Static scanlines on the mast only: no full-screen overlay over moving content. */
.mast::after {
  content: "";
  position: absolute;
  inset: 0;
  pointer-events: none;
  background: repeating-linear-gradient(to bottom, transparent 0 2px, rgba(0, 0, 0, 0.18) 2px 3px);
}
.brand {
  margin: 0;
  font-family: var(--font-display);
  font-weight: 700;
  font-size: clamp(2rem, 4.4vw, 4.5rem);
  letter-spacing: 0.18em;
  color: var(--cyan);
  text-shadow: 0 0 24px rgba(61, 231, 255, 0.35);
  line-height: 1;
}
.tag {
  margin: 0;
  white-space: nowrap;
  color: var(--muted);
  font-size: 0.85rem;
  letter-spacing: 0.12em;
  text-transform: uppercase;
}
@media (max-width: 1280px) {
  .tag {
    display: none;
  }
}
.mast-nav {
  margin-left: auto;
  display: flex;
  gap: 0.5rem;
  flex-wrap: wrap;
  position: relative;
  z-index: 1;
}
.mast :deep(.hud-chip) {
  position: relative;
  z-index: 1;
}
</style>
