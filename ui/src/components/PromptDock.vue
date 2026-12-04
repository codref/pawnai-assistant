<script setup lang="ts">
// Prompt dock: talk to PAWN from the HUD. Open by default during a recording
// (PAWN is muted then and answers as text), collapsible otherwise.
// Typed text is routed like speech; Drop sends a quick drop to pawn-server;
// Note / Screenshot / Flush / Stop act on the running take; presets come from
// hud.prompts in the config.
import { computed, ref, watch } from "vue";
import { recorderApi } from "@/api/settings";
import { useListen } from "@/stores/listen";
import { useLog } from "@/stores/log";
import { usePrompt } from "@/stores/prompt";
import { useRecorder } from "@/stores/recorder";

const prompt = usePrompt();
const listen = useListen();
const rec = useRecorder();
const log = useLog();

const text = ref("");
const input = ref<HTMLInputElement | null>(null);
// null = follow the recorder (open during a take); a click pins it.
const pinned = ref<boolean | null>(null);
watch(() => rec.recording, () => (pinned.value = null));
const open = computed(() => pinned.value ?? rec.recording);

const busy = computed(() => listen.busy);
const presets = computed(() => prompt.visible(rec.recording));
const hint = computed(() => {
  if (busy.value) return "PAWN is busy — Stop (Esc) or wait.";
  if (listen.reason === "recording") return "Recording: PAWN is muted and answers here as text.";
  return "Enter sends like a spoken command.";
});

function done(ok: boolean) {
  if (ok) text.value = "";
  else log.push("note", "Not sent — the HUD is offline.");
  input.value?.focus();
}

function send() {
  if (text.value.trim() && !busy.value) done(prompt.send(text.value));
}

function drop() {
  if (text.value.trim()) done(prompt.drop(text.value));
}

function preset(t: string) {
  if (!busy.value && !prompt.send(t)) log.push("note", "Not sent — the HUD is offline.");
}

async function act(action: "flush" | "screenshot" | "stop" | "note") {
  try {
    if (action === "note") {
      const t = text.value.trim();
      if (!t) return;
      await recorderApi.note(t);
      text.value = "";
    } else {
      await recorderApi.act(action);
    }
  } catch (e) {
    log.push("fault", `Recorder ${action} failed: ${e instanceof Error ? e.message : e}`);
  }
}
</script>

<template>
  <section class="panel dock-prompt" :class="{ closed: !open, rec: rec.recording }">
    <h2>
      <button type="button" class="dp-toggle" :aria-expanded="open" @click="pinned = !open">
        {{ open ? "▾" : "▸" }} prompt
      </button>
      <span v-if="rec.recording" class="dp-rec">● REC</span>
    </h2>
    <template v-if="open">
      <form class="dp-form" @submit.prevent="send">
        <input
          ref="input"
          v-model="text"
          class="hud-input"
          :placeholder="rec.recording ? 'ask PAWN, or a note for the take…' : 'ask PAWN…'"
          aria-label="Prompt"
          maxlength="500"
        />
        <button type="submit" class="hud-btn" :disabled="!text.trim() || busy" title="Run like a spoken command (Enter)">Send</button>
      </form>
      <div class="dp-row">
        <button type="button" class="hud-btn" :disabled="!text.trim()" title="Quick drop to pawn-server (drop: …)" @click="drop">Drop</button>
        <template v-if="rec.recording">
          <button type="button" class="hud-btn" :disabled="!text.trim()" title="Timestamped note in this take" @click="act('note')">Note</button>
          <button v-if="rec.status.screenshots_enabled" type="button" class="hud-btn" @click="act('screenshot')">Screenshot</button>
          <button type="button" class="hud-btn" title="Close the current chunk now" @click="act('flush')">Flush</button>
          <button type="button" class="hud-btn rec" @click="act('stop')">■ Stop take</button>
        </template>
      </div>
      <div v-if="presets.length" class="dp-presets" role="group" aria-label="Presets">
        <button
          v-for="p in presets"
          :key="p.label + p.text"
          type="button"
          class="hud-chip dp-chip"
          :disabled="busy"
          :title="p.text"
          @click="preset(p.text)"
        >
          {{ p.label }}
        </button>
      </div>
      <p class="dp-hint">{{ hint }}</p>
    </template>
  </section>
</template>

<style scoped>
.dock-prompt {
  display: grid;
  gap: 0.5rem;
}
.dock-prompt.rec {
  border-color: var(--rec);
}
.dock-prompt h2 {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  margin: 0;
}
.dp-toggle {
  all: unset;
  cursor: pointer;
}
.dp-toggle:focus-visible {
  outline: 1px solid var(--cyan);
}
.dp-rec {
  font-size: 0.65rem;
  color: var(--rec);
  letter-spacing: 0.12em;
}
.dp-form {
  display: flex;
  gap: 0.4rem;
}
.dp-form .hud-input {
  flex: 1;
  min-width: 0;
}
.dp-row,
.dp-presets {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
}
.dp-chip {
  font: inherit;
  font-size: 0.72rem;
  letter-spacing: 0.08em;
  padding: 0.25rem 0.6rem;
  cursor: pointer;
}
.dp-chip:hover:not(:disabled),
.dp-chip:focus-visible {
  border-color: var(--cyan);
  outline: none;
}
.dp-chip:disabled {
  opacity: 0.45;
  cursor: default;
}
.dp-hint {
  margin: 0;
  font-size: 0.68rem;
  color: var(--muted);
}
</style>
