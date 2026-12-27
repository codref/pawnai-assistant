<script setup lang="ts">
// Controls of the running take, opened from the REC chip (click, R, N). Stop is
// a second, deliberate step here, so a misclick on the chip cannot end a call.
import { nextTick, onMounted, ref } from "vue";
import { recorderApi } from "@/api/settings";
import { errorText } from "@/api/http";
import { useRecorder } from "@/stores/recorder";

const props = defineProps<{ focus?: "stop" | "note" }>();
const emit = defineEmits<{ close: [] }>();
const rec = useRecorder();
const note = ref("");
const error = ref("");
const done = ref("");
const input = ref<HTMLInputElement | null>(null);
const stopBtn = ref<HTMLButtonElement | null>(null);

onMounted(async () => {
  await nextTick();
  (props.focus === "note" ? input.value : stopBtn.value)?.focus();
});

async function run(fn: () => Promise<unknown>, said: string, close = false) {
  if (rec.busy) return;
  rec.busy = true;
  error.value = "";
  done.value = "";
  try {
    await fn();
    done.value = said;
    if (close) emit("close");
  } catch (e) {
    error.value = errorText(e);
  } finally {
    rec.busy = false;
  }
}

function sendNote() {
  const text = note.value.trim();
  if (!text) return;
  void run(async () => {
    await recorderApi.note(text);
    note.value = "";
  }, "note added", props.focus === "note");
}
</script>

<template>
  <div class="rtm" role="dialog" aria-label="Recording controls" @keydown.esc.stop="emit('close')">
    <form class="rtm-note" @submit.prevent="sendNote">
      <input ref="input" v-model="note" class="hud-input" placeholder="note…" aria-label="Note" maxlength="500" />
      <button type="submit" class="hud-btn" :disabled="!note.trim() || rec.busy">Note</button>
    </form>
    <div class="rtm-ctl">
      <button type="button" class="hud-btn" :disabled="rec.busy" title="Mark this moment (B)" @click="run(() => recorderApi.act('mark'), 'marked')">★ Mark</button>
      <button v-if="rec.status.screenshots_enabled" type="button" class="hud-btn" :disabled="rec.busy" @click="run(() => recorderApi.act('screenshot'), 'screenshot taken')">Screenshot</button>
      <button ref="stopBtn" type="button" class="hud-btn rec" :disabled="rec.busy" @click="run(() => recorderApi.act('stop'), '', true)">■ Stop</button>
    </div>
    <div v-if="error" class="rtm-err" role="alert">{{ error }}</div>
    <div v-else-if="done" class="rtm-dim" role="status">{{ done }}</div>
  </div>
</template>

<style scoped>
.rtm {
  display: grid;
  gap: 0.6rem;
  padding: 0.8rem;
  width: min(20rem, calc(100vw - 2rem));
  background: var(--panel);
  color: var(--text);
  font-family: var(--font-mono);
  font-size: 0.85rem;
}
.rtm-note {
  display: grid;
  grid-template-columns: 1fr auto;
  gap: 0.4rem;
}
.rtm-ctl {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
}
.rtm-ctl .rec {
  margin-left: auto;
}
.rtm-dim {
  color: var(--muted);
  font-size: 0.75rem;
}
.rtm-err {
  color: var(--fault);
  overflow-wrap: anywhere;
}
</style>
