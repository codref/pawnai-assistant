<script setup lang="ts">
// Wake threshold: the slider sits over the live wake score so you can see how far
// your voice (and the room) gets from it. Holds the fast meter while visible.
import { onBeforeUnmount, onMounted } from "vue";
import { socket } from "@/api/socket";
import type { FieldSpec } from "@/api/settings";
import { useTelemetry } from "@/stores/telemetry";
import Sparkline from "../Sparkline.vue";

const props = defineProps<{ field: FieldSpec; value: number }>();
const emit = defineEmits<{ update: [value: number] }>();
const tel = useTelemetry();
onMounted(() => socket.holdFastMeter("settings:wake", true));
onBeforeUnmount(() => socket.holdFastMeter("settings:wake", false));
</script>

<template>
  <div class="wt">
    <div class="wt-row">
      <q-slider dark dense color="primary" :min="props.field.min ?? 0" :max="props.field.max ?? 1" :step="props.field.step ?? 0.01" :model-value="value" @update:model-value="emit('update', Number($event))" />
      <output>{{ Number(value).toFixed(2) }}</output>
    </div>
    <Sparkline :threshold="value" />
    <p class="wt-live">live score {{ (tel.meter?.wake_score ?? 0).toFixed(3) }} · say the wake word to see it cross the line</p>
  </div>
</template>

<style scoped>
.wt {
  flex: 1;
  display: grid;
  gap: 0.3rem;
}
.wt-row {
  display: flex;
  align-items: center;
  gap: 0.9rem;
}
.wt-row .q-slider {
  flex: 1;
}
output {
  width: 3rem;
  color: var(--cyan);
  text-align: right;
}
.wt-live {
  margin: 0;
  font-size: 0.68rem;
  color: var(--muted);
}
</style>
