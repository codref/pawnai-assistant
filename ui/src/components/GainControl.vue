<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useGain } from "@/stores/gain";

const store = useGain();
const dragging = ref(false);
const local = ref(50);

watch(
  () => store.gain?.value,
  (v) => {
    if (v != null && !dragging.value) local.value = v;
  },
  { immediate: true },
);

const label = computed(() => {
  const g = store.gain;
  if (!g) return "";
  const v = Number(local.value);
  const base = g.unit === "dB" ? `${v > 0 ? "+" : ""}${v.toFixed(1)} dB` : `${Math.round(v)}%`;
  const db = !dragging.value && g.unit !== "dB" && g.db != null ? ` · ${g.db > 0 ? "+" : ""}${Number(g.db).toFixed(1)} dB` : "";
  return base + db;
});

function onInput(e: Event) {
  local.value = Number((e.target as HTMLInputElement).value);
  store.set(local.value);
}
</script>

<template>
  <div v-if="store.gain" class="gain">
    <label for="gain-knob"><span>{{ store.gain.label }}</span><output>{{ label }}</output></label>
    <input
      id="gain-knob"
      type="range"
      :min="store.gain.min"
      :max="store.gain.max"
      :step="store.gain.step"
      :value="local"
      @pointerdown="dragging = true"
      @pointerup="dragging = false"
      @input="onInput"
    />
    <p class="hint">aim for peaks around −6 dBFS; red = clipping</p>
  </div>
</template>

<style scoped>
.gain {
  margin-top: 0.7rem;
}
label {
  display: flex;
  justify-content: space-between;
  font-size: 0.72rem;
  color: var(--muted);
}
output {
  color: var(--cyan);
}
input {
  width: 100%;
  margin: 0.35rem 0 0;
}
.hint {
  margin: 0.2rem 0 0;
  font-size: 0.66rem;
  color: var(--muted);
}
</style>
