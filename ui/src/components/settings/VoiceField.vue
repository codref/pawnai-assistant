<script setup lang="ts">
// Piper voice picker (catalogue for the reply language) with a TEST button.
import { onMounted, ref } from "vue";
import { settingsApi } from "@/api/settings";
import { errorText } from "@/api/http";

const props = defineProps<{ value: string }>();
const emit = defineEmits<{ update: [value: string] }>();
const options = ref<{ label: string; value: string }[]>([]);
const note = ref("");
const testing = ref(false);

onMounted(async () => {
  try {
    const res = await settingsApi.voices();
    options.value = res.voices.map((v) => ({
      label: `${v.installed ? "✓ " : ""}${v.id} · ${v.quality}${v.speakers > 1 ? ` · ${v.speakers} speakers` : ""} · ${v.size_mb} MB`,
      value: v.id,
    }));
    if (!res.online) note.value = "catalogue offline: showing downloaded voices only";
  } catch (e) {
    note.value = errorText(e);
  }
});

async function test() {
  testing.value = true;
  note.value = "speaking… (first use downloads the voice)";
  try {
    const r = await settingsApi.testVoice({ voice: props.value });
    note.value = `synth ${r.synth_ms} ms · audio ${r.duration_ms} ms`;
  } catch (e) {
    note.value = errorText(e);
  } finally {
    testing.value = false;
  }
}
</script>

<template>
  <div class="vf">
    <div class="vf-row">
      <q-select dark dense outlined square emit-value map-options use-input new-value-mode="add-unique" input-debounce="0" :options="options" :model-value="value" @update:model-value="emit('update', String($event))" />
      <button type="button" class="hud-btn" :disabled="testing" @click="test">{{ testing ? "…" : "Test" }}</button>
    </div>
    <p v-if="note" class="vf-note">{{ note }}</p>
  </div>
</template>

<style scoped>
.vf {
  flex: 1;
  display: grid;
  gap: 0.3rem;
}
.vf-row {
  display: flex;
  gap: 0.5rem;
  align-items: center;
}
.vf-row .q-field {
  flex: 1;
  min-width: 0;
}
.vf-note {
  margin: 0;
  font-size: 0.68rem;
  color: var(--muted);
}
</style>
