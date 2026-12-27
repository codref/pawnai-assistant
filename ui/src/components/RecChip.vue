<script setup lang="ts">
// Mast REC control: idle → a REC button that starts a take; recording → a live
// "● REC hh:mm:ss · ch NN" chip; offline → greyed "REC ⨯". It turns into NO SIGNAL
// when the source stops, and counts uploads after the take.
// Idle click opens the start popover (session name, source, combined sink),
// a click during a take its controls. Shift-click, or `quick` (the pill window),
// starts right away; the pill stops on a second click.
import { computed, onBeforeUnmount, ref, watch } from "vue";
import RecStartPopover from "@/components/RecStartPopover.vue";
import RecTakeMenu from "@/components/RecTakeMenu.vue";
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
const focus = ref<"stop" | "note">("stop");
const arming = ref(false); // pill: "click again to stop"
let disarm: ReturnType<typeof setTimeout> | undefined;
const now = ref(Date.now());
let stopTick: (() => void) | null = null;

watch(
  () => rec.recording,
  (on) => {
    stopTick?.();
    stopTick = on ? onSecond(() => (now.value = Date.now())) : null;
    now.value = Date.now();
    menu.value = false;
    arming.value = false;
  },
  { immediate: true },
);
watch(
  () => rec.menuRequest.seq,
  () => {
    if (props.quick || !rec.online) return;
    focus.value = rec.menuRequest.focus;
    menu.value = true;
  },
);
onBeforeUnmount(() => {
  stopTick?.();
  clearTimeout(disarm);
});

const clock = computed(() => fmtClock(rec.elapsedAt(now.value)));
const silent = computed(() => Math.floor(rec.silentAt(now.value)));
const phase = computed(() => {
  if (rec.state === "starting" || rec.state === "stopping") return `${rec.state.toUpperCase()}…`;
  return "";
});
const sending = computed(() => {
  const d = rec.delivery;
  if (!d || rec.recording) return "";
  return d.total > 1 ? `${d.done}/${d.total}` : "…";
});
const title = computed(() => {
  if (!rec.online) return "Recorder not reachable";
  if (rec.lost) return "No audio arrives from the source: trying to reconnect. What is said now is not recorded.";
  if (rec.recording) return props.quick ? "Stop recording (click twice)" : "Recording controls (R)";
  if (rec.delivery?.error) return `Uploads are waiting, everything is saved here: ${rec.delivery.error}`;
  if (sending.value) return "Sending the last recording";
  return props.quick ? "Start recording" : "Start recording… (shift-click: start now)";
});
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
  if (!props.quick && (rec.recording || !ev.shiftKey)) {
    focus.value = "stop";
    menu.value = !menu.value;
    return;
  }
  if (rec.recording && !arming.value) {
    arming.value = true;
    clearTimeout(disarm);
    disarm = setTimeout(() => (arming.value = false), 3000);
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
    :class="{ on: rec.recording, off: !rec.online, busy: rec.busy || !!phase, lost: rec.lost, waiting: !!rec.delivery?.error && !rec.recording }"
    :disabled="!rec.online || rec.busy"
    :aria-pressed="rec.recording"
    :title="title"
    :aria-haspopup="!quick ? 'dialog' : undefined"
    :aria-expanded="!quick ? menu : undefined"
    @click="toggle"
  >
    <template v-if="!rec.online">REC ⨯</template>
    <template v-else-if="phase"><i class="dot" aria-hidden="true" />{{ phase }}</template>
    <template v-else-if="arming"><i class="dot" aria-hidden="true" />STOP? click again</template>
    <template v-else-if="rec.lost"><span role="alert">⚠ NO SIGNAL {{ fmtClock(rec.lostAt(now)) }}</span></template>
    <template v-else-if="rec.recording">
      <i class="dot" aria-hidden="true" />REC {{ clock }} · ch {{ chunk }}
      <span v-if="silent" class="amb capturing" title="Nothing but silence: is this the right source?">SILENT {{ silent }}s</span>
    </template>
    <template v-else>
      <i class="dot idle" aria-hidden="true" />REC
      <span v-if="sending" class="amb">⇪ {{ sending }}</span>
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
      <RecTakeMenu v-if="menu && rec.recording" :focus="focus" @close="menu = false" />
      <RecStartPopover v-else-if="menu" @started="menu = false" @cancel="menu = false" />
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
.rec.lost {
  color: #fff;
  background: var(--fault);
  border-color: var(--fault);
}
.rec.waiting {
  border-color: var(--amber);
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
