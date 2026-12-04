<script setup lang="ts">
import { useTelemetry } from "@/stores/telemetry";
import { socket } from "@/api/socket";

const tel = useTelemetry();
const connected = socket.connected;
</script>

<template>
  <div v-if="!connected" class="hud-chip state lost" role="status">LINK LOST</div>
  <div
    v-else-if="tel.status.wake_paused && tel.state === 'IDLE'"
    class="hud-chip state"
    data-state="PAUSED"
    role="status"
    :title="tel.status.wake_pause_reason === 'recording' ? 'Muted while recording (P to listen)' : 'Wake word paused (P)'"
  >
    PAUSED
  </div>
  <div v-else class="hud-chip state" :data-state="tel.state" role="status" aria-live="polite">{{ tel.state }}</div>
</template>

<style scoped>
.state[data-state="STIR"],
.state[data-state="AWAKE"] {
  border-color: var(--amber);
  color: var(--amber);
}
.state[data-state="LISTEN"],
.state[data-state="HOLD"] {
  border-color: var(--cyan);
  box-shadow: 0 0 12px rgba(61, 231, 255, 0.25);
}
.state[data-state="BUSY"] {
  border-color: var(--amber);
  color: var(--amber);
  animation: pulse 0.9s ease-in-out infinite;
}
.state[data-state="THINK"] {
  border-color: var(--think);
  color: var(--think);
  animation: pulse 0.6s ease-in-out infinite;
}
.state[data-state="SPEAK"] {
  border-color: var(--speak);
  color: var(--speak);
  box-shadow: 0 0 12px rgba(125, 255, 176, 0.25);
}
.state[data-state="PAUSED"] {
  color: var(--muted);
  border-style: dashed;
}
.state[data-state="FAULT"],
.lost {
  border-color: var(--fault);
  color: var(--fault);
}
</style>
