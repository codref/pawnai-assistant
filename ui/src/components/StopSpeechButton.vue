<script setup lang="ts">
// Big "stop" while PAWN thinks or talks: cuts the reply at once and goes back
// to idle (no beep, no re-listen). Esc does the same.
import { useListen } from "@/stores/listen";

defineProps<{ compact?: boolean }>();
const listen = useListen();
</script>

<template>
  <Transition name="stop-fade">
    <button
      v-if="listen.busy"
      type="button"
      class="hud-btn danger stop-speech"
      :class="{ compact }"
      title="Stop PAWN now (Esc)"
      @click="listen.stopSpeaking()"
    >
      ■ Stop<kbd v-if="!compact">Esc</kbd>
    </button>
  </Transition>
</template>

<style scoped>
.stop-speech {
  font-size: 1rem;
  letter-spacing: 0.2em;
  padding: 0.55rem 1.4rem;
  box-shadow: 0 0 18px rgba(255, 70, 70, 0.25);
}
.stop-speech.compact {
  font-size: 0.72rem;
  padding: 0.25rem 0.6rem;
  box-shadow: none;
}
.stop-fade-enter-active,
.stop-fade-leave-active {
  transition: opacity 0.15s;
}
.stop-fade-enter-from,
.stop-fade-leave-to {
  opacity: 0;
}
</style>
