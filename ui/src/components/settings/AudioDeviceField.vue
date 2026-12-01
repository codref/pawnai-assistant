<script setup lang="ts">
// Input device picker (sounddevice list from the server) with the active mic's level.
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { socket } from "@/api/socket";
import { settingsApi } from "@/api/settings";
import { errorText } from "@/api/http";
import { useTelemetry } from "@/stores/telemetry";

defineProps<{ value: number | string | null }>();
const emit = defineEmits<{ update: [value: number | string | null] }>();
const tel = useTelemetry();
const devices = ref<{ label: string; value: string | null; skip?: boolean }[]>([]);
const active = ref<string | null>(null);
const error = ref("");

async function load() {
  error.value = "";
  try {
    const res = await settingsApi.devices();
    active.value = res.active;
    devices.value = [
      { label: "auto (pulse → sysdefault → hw)", value: null },
      // Saved by name: indices shift whenever a device is plugged in or out.
      ...res.devices.map((d) => ({
        label: `${d.index} · ${d.name} · ${d.hostapi}${d.skip ? " (skipped by auto)" : ""}`,
        value: d.name,
        skip: d.skip,
      })),
    ];
  } catch (e) {
    error.value = errorText(e);
  }
}

onMounted(() => {
  void load();
  socket.holdFastMeter("settings:device", true);
});
onBeforeUnmount(() => socket.holdFastMeter("settings:device", false));

const level = computed(() => Math.max(0, Math.min(1, ((tel.meter?.rms_db ?? -60) + 60) / 50)));
</script>

<template>
  <div class="ad">
    <div class="ad-row">
      <q-select dark dense outlined square emit-value map-options :options="devices" :model-value="value" use-input new-value-mode="add-unique" input-debounce="0" @update:model-value="emit('update', $event)" />
      <button type="button" class="hud-btn" @click="load">Rescan</button>
    </div>
    <div class="ad-live">
      <span>active: {{ active ?? "—" }}</span>
      <div class="ad-bar"><i :style="{ transform: `scaleX(${level})` }" /></div>
    </div>
    <p v-if="error" class="ad-err">{{ error }}</p>
  </div>
</template>

<style scoped>
.ad {
  flex: 1;
  display: grid;
  gap: 0.35rem;
}
.ad-row {
  display: flex;
  gap: 0.5rem;
  align-items: center;
}
.ad-row .q-field {
  flex: 1;
  min-width: 0;
}
.ad-live {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  font-size: 0.68rem;
  color: var(--muted);
}
.ad-bar {
  flex: 1;
  height: 5px;
  background: #041018;
  border: 1px solid var(--cyan-dim);
  overflow: hidden;
}
.ad-bar i {
  display: block;
  height: 100%;
  background: linear-gradient(90deg, var(--cyan-dim), var(--cyan));
  transform-origin: left;
  transition: transform 80ms linear;
}
.ad-err {
  margin: 0;
  color: var(--fault);
  font-size: 0.72rem;
}
</style>
