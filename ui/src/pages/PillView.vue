<script setup lang="ts">
// /pill: the desktop app's compact always-on-top window. Orb, state and REC only;
// the whole pill drags the window, double-click opens the full HUD.
import PresenceOrb from "@/components/PresenceOrb.vue";
import RecChip from "@/components/RecChip.vue";
import RecorderRing from "@/components/RecorderRing.vue";
import RecWaveform from "@/components/RecWaveform.vue";
import ListenChip from "@/components/ListenChip.vue";
import StateChip from "@/components/StateChip.vue";
import StopSpeechButton from "@/components/StopSpeechButton.vue";
import { desktopBridge } from "@/lib/desktop";
import { useRecorder } from "@/stores/recorder";

const rec = useRecorder();

function full() {
  desktopBridge()?.setPill(false);
}
</script>

<template>
  <div class="pill" @dblclick="full">
    <div class="pill-orb"><PresenceOrb><template #rings><RecorderRing /></template></PresenceOrb></div>
    <div class="pill-side">
      <div class="pill-row"><StateChip /><StopSpeechButton compact /></div>
      <div class="pill-row"><ListenChip /><RecChip quick /></div>
      <RecWaveform v-if="rec.recording" class="pill-wave" :seconds="4" :bar="2" />
    </div>
  </div>
</template>

<style scoped>
.pill {
  height: 100vh;
  display: flex;
  align-items: center;
  gap: 0.6rem;
  padding: 0.4rem 0.8rem 0.4rem 0.4rem;
  background: #05080cf2;
  border: 1px solid var(--cyan-dim);
  clip-path: var(--chamfer-md);
  -webkit-app-region: drag;
  user-select: none;
  overflow: hidden;
}
.pill-orb {
  position: relative;
  width: 84px;
  height: 84px;
  flex: none;
}
.pill-side {
  display: grid;
  gap: 0.35rem;
  justify-items: start;
}
.pill-row {
  display: flex;
  align-items: center;
  gap: 0.35rem;
}
.pill-wave {
  height: 1.2rem;
  width: 100%;
  min-width: 8rem;
}
.pill-side :deep(button) {
  -webkit-app-region: no-drag;
}
.pill-side :deep(.hud-chip) {
  font-size: 0.72rem;
  padding: 0.25rem 0.6rem;
}
</style>
