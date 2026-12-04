<script setup lang="ts">
import MastBar from "@/components/MastBar.vue";
import PresenceOrb from "@/components/PresenceOrb.vue";
import PromptDock from "@/components/PromptDock.vue";
import StopSpeechButton from "@/components/StopSpeechButton.vue";
import TelemetryPanels from "@/components/TelemetryPanels.vue";
import TranscriptLog from "@/components/TranscriptLog.vue";
import WindowLayer from "@/components/wm/WindowLayer.vue";
import { useHudUi } from "@/stores/ui";

const ui = useHudUi();
</script>

<template>
  <div class="frame">
    <MastBar>
      <template #nav><slot name="nav" /></template>
      <template #chips><slot name="chips" /></template>
    </MastBar>
    <main class="stage">
      <PresenceOrb>
        <template #rings><slot name="rings" /></template>
      </PresenceOrb>
      <WindowLayer />
      <div class="stage-stop"><StopSpeechButton /></div>
    </main>
    <aside class="dock">
      <TelemetryPanels v-if="ui.telemetry" />
      <PromptDock />
      <TranscriptLog />
    </aside>
  </div>
</template>

<style scoped>
.frame {
  display: grid;
  grid-template-columns: 1fr minmax(280px, 340px);
  grid-template-rows: auto 1fr;
  grid-template-areas:
    "mast mast"
    "stage dock";
  height: 100vh;
  padding: 1.25rem 1.5rem 1.5rem;
  gap: 1rem;
}
.stage {
  grid-area: stage;
  position: relative;
  min-height: 0;
  border: 1px solid var(--cyan-dim);
  background: linear-gradient(160deg, #071018 0%, #05080c 100%);
  clip-path: polygon(0 0, calc(100% - var(--clip)) 0, 100% var(--clip), 100% 100%, var(--clip) 100%, 0 calc(100% - var(--clip)));
}
.stage-stop {
  position: absolute;
  left: 50%;
  bottom: 1.25rem;
  transform: translateX(-50%);
  z-index: 30;
}
.dock {
  grid-area: dock;
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
  min-height: 0;
  overflow: auto;
}
@media (max-width: 900px) {
  .frame {
    grid-template-columns: minmax(0, 1fr);
    grid-template-areas:
      "mast"
      "stage"
      "dock";
    overflow: auto;
    height: auto;
    min-height: 100vh;
    padding: 1rem;
  }
  .stage {
    display: flex;
    flex-direction: column;
    min-height: 280px;
  }
}
</style>
