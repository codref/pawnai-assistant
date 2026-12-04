<script setup lang="ts">
// Mast mic chip: is PAWN listening for the wake word? A recording mutes it on
// its own (listen.mute_while_recording); click flips it either way (P), and
// "auto" drops the override so it follows recordings again.
import { computed } from "vue";
import { useListen } from "@/stores/listen";

const listen = useListen();

const label = computed(() => {
  if (!listen.paused) return "LIVE";
  return listen.reason === "recording" ? "MUTED · REC" : "MUTED";
});
const title = computed(() => {
  const head = listen.paused
    ? listen.reason === "recording"
      ? "Muted while recording: PAWN does not hear the wake word and replies as text only."
      : "Muted: the wake word is ignored."
    : listen.override === false && listen.recording
      ? "Listening during the recording (override): PAWN may speak into the take."
      : "Listening for the wake word.";
  return `${head} Click to ${listen.paused ? "listen" : "mute"} (P).`;
});
</script>

<template>
  <span class="listen-wrap">
    <button
      type="button"
      class="hud-chip listen"
      :class="{ muted: listen.paused, rec: listen.reason === 'recording', forced: listen.override !== null }"
      :aria-pressed="listen.paused"
      :title="title"
      @click="listen.toggle()"
    >
      <span class="mic" aria-hidden="true">{{ listen.paused ? "◌" : "●" }}</span>
      <span>MIC</span>
      <span class="mode">{{ label }}</span>
    </button>
    <button
      v-if="listen.override !== null"
      type="button"
      class="hud-chip auto"
      title="Follow recordings again (mute during takes, listen otherwise)"
      @click="listen.set(null)"
    >
      ↺ AUTO
    </button>
  </span>
</template>

<style scoped>
.listen-wrap {
  display: inline-flex;
  gap: 0.35rem;
  position: relative;
  z-index: 1;
}
.listen,
.auto {
  font: inherit;
  font-size: 0.85rem;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 0.45rem;
}
.listen:hover,
.listen:focus-visible,
.auto:hover,
.auto:focus-visible {
  border-color: var(--cyan);
  outline: none;
}
.mic {
  font-size: 0.7rem;
  color: var(--speak);
}
.mode {
  font-size: 0.68rem;
  letter-spacing: 0.1em;
  color: var(--muted);
}
.listen.muted {
  color: var(--muted);
  border-style: dashed;
}
.listen.muted .mic {
  color: var(--muted);
}
.listen.rec {
  color: var(--rec);
  border-color: var(--rec);
}
.listen.rec .mode {
  color: inherit;
}
.listen.forced:not(.muted) {
  border-color: var(--amber);
}
.auto {
  font-size: 0.68rem;
  letter-spacing: 0.1em;
  color: var(--amber);
  border-color: var(--amber);
}
</style>
