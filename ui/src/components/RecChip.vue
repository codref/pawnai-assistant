<script setup lang="ts">
// Mast REC control: idle → a REC button that starts a take; recording → a live
// "● REC hh:mm:ss · ch NN" chip (click stops); offline → greyed "REC ⨯".
// Idle click opens the start popover (session name, source, combined sink);
// shift-click, or `quick` (the pill window), starts right away with the defaults.
import { computed, onBeforeUnmount, ref, watch } from "vue";
import RecStartPopover from "@/components/RecStartPopover.vue";
import { recorderApi } from "@/api/settings";
import { errorText } from "@/api/http";
import { onSecond } from "@/lib/ticker";
import { fmtClock, useRecorder } from "@/stores/recorder";
import { useLog } from "@/stores/log";
import { useHudUi } from "@/stores/ui";

const props = defineProps<{ quick?: boolean }>();
const rec = useRecorder();
const log = useLog();
const hud = useHudUi();
const menu = ref(false);
const now = ref(Date.now());
let stopTick: (() => void) | null = null;

watch(
  () => rec.recording,
  (on) => {
    stopTick?.();
    stopTick = on ? onSecond(() => (now.value = Date.now())) : null;
    now.value = Date.now();
  },
  { immediate: true },
);
onBeforeUnmount(() => stopTick?.());

const clock = computed(() => fmtClock(rec.elapsedAt(now.value)));
// Ambient: "listening" (outline) while idle; "capturing" (amber pulse) while a conversation is open.
const amb = computed(() => {
  const a = rec.ambient;
  if (!a?.enabled || rec.recording || a.paused) return "";
  return a.current && a.current.state !== "discarded" ? "capturing" : "listening";
});
const chunk = computed(() => {
  const list = rec.status.chunks ?? [];
  return String(list.length + 1).padStart(2, "0");
});

// The AMB tag opens the ambient window (the HUD only: the pill has no window layer).
function onAmb(ev: MouseEvent) {
  if (props.quick) return;
  ev.stopPropagation();
  hud.toggleAmbient();
}

async function toggle(ev: MouseEvent) {
  if (rec.busy) return;
  if (!rec.recording && !props.quick && !ev.shiftKey) {
    menu.value = !menu.value;
    return;
  }
  rec.busy = true;
  try {
    if (rec.recording) await recorderApi.act("stop");
    else await recorderApi.start();
  } catch (e) {
    log.push("fault", `recorder: ${errorText(e)}`, [], "⚠");
  } finally {
    rec.busy = false;
  }
}
</script>

<template>
  <button
    v-if="!rec.status.disabled"
    type="button"
    class="hud-chip rec"
    :class="{ on: rec.recording, off: !rec.online, busy: rec.busy }"
    :disabled="!rec.online || rec.busy"
    :aria-pressed="rec.recording"
    :title="rec.online ? (rec.recording ? 'Stop recording' : quick ? 'Start recording' : 'Start recording… (shift-click: start now)') : 'Recorder not reachable'"
    :aria-haspopup="!quick && !rec.recording ? 'dialog' : undefined"
    :aria-expanded="!quick && !rec.recording ? menu : undefined"
    @click="toggle"
  >
    <template v-if="!rec.online">REC ⨯</template>
    <template v-else-if="rec.recording"><i class="dot" aria-hidden="true" />REC {{ clock }} · ch {{ chunk }}</template>
    <template v-else>
      <i class="dot idle" aria-hidden="true" />REC
      <span
        v-if="amb"
        class="amb"
        :class="amb"
        :title="(amb === 'capturing' ? 'Ambient: capturing a conversation' : 'Ambient: listening') + (quick ? '' : ' — click for the ambient window')"
        @click="onAmb"
      >AMB</span>
    </template>
    <q-menu
      v-if="!quick"
      v-model="menu"
      no-parent-event
      anchor="bottom left"
      self="top left"
      :offset="[0, 6]"
      class="rec-menu"
    >
      <RecStartPopover v-if="menu" @started="menu = false" @cancel="menu = false" />
    </q-menu>
  </button>
</template>

<style scoped>
.rec {
  font: inherit;
  font-size: 0.85rem;
  cursor: pointer;
  color: var(--muted);
  border-color: var(--line);
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  font-variant-numeric: tabular-nums;
}
.rec:hover:not(:disabled),
.rec:focus-visible {
  color: var(--rec);
  border-color: var(--rec);
  outline: none;
}
.rec.on {
  color: var(--rec);
  border-color: var(--rec);
  box-shadow: 0 0 12px rgba(255, 45, 85, 0.25);
}
.rec.off {
  opacity: 0.6;
  cursor: not-allowed;
}
.rec.busy {
  opacity: 0.7;
}
.dot {
  width: 0.55rem;
  height: 0.55rem;
  border-radius: 50%;
  background: var(--rec);
  box-shadow: 0 0 8px var(--rec);
  animation: blink 1s steps(2, jump-none) infinite;
}
.amb {
  font-size: 0.68rem;
  letter-spacing: 0.1em;
  padding: 0 0.3rem;
  border: 1px solid var(--line);
  color: var(--muted);
}
.amb.capturing {
  color: var(--amber);
  border-color: var(--amber);
  animation: amb-pulse 2s ease-in-out infinite;
}
@keyframes amb-pulse {
  50% {
    opacity: 0.45;
  }
}
@media (prefers-reduced-motion: reduce) {
  .amb.capturing {
    animation: none;
  }
}
.dot.idle {
  animation: none;
  background: transparent;
  border: 1px solid currentColor;
  box-shadow: none;
}
</style>
