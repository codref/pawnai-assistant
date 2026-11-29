<script setup lang="ts">
// Desktop app settings (Electron only): autostart, tray, hotkeys, services.
import { onMounted, ref } from "vue";
import { Notify } from "quasar";
import { desktopBridge, type DesktopSettings } from "@/lib/desktop";

const bridge = desktopBridge();
const s = ref<DesktopSettings | null>(null);
const services = ref<Record<string, string>>({});

onMounted(async () => {
  if (!bridge) return;
  s.value = await bridge.getSettings();
  services.value = await bridge.serviceStatus();
});

async function patch(p: Partial<DesktopSettings>) {
  if (!bridge) return;
  try {
    s.value = await bridge.setSettings(p);
  } catch (e) {
    Notify.create({ type: "negative", message: String(e) });
  }
}

async function svc(name: "assistant" | "recorder", action: "start" | "stop" | "restart") {
  if (!bridge) return;
  services.value = await bridge.serviceAction(name, action);
}
</script>

<template>
  <div v-if="s" class="ds">
    <section class="panel">
      <h2>Startup</h2>
      <q-toggle :model-value="s.autostart" dark color="primary" label="Start with the desktop session" @update:model-value="patch({ autostart: $event })" />
      <q-toggle :model-value="s.startMinimized" dark color="primary" label="Start in the tray (no window)" @update:model-value="patch({ startMinimized: $event })" />
      <q-toggle :model-value="s.pillOnStart" dark color="primary" label="Open as the compact pill" @update:model-value="patch({ pillOnStart: $event })" />
    </section>
    <section class="panel">
      <h2>Window</h2>
      <q-toggle :model-value="s.closeToTray" dark color="primary" label="Closing the window keeps PAWN in the tray (frees the window's memory)" @update:model-value="patch({ closeToTray: $event })" />
      <q-toggle :model-value="s.notifications" dark color="primary" label="Desktop notifications (recording stopped, upload failed, alerts)" @update:model-value="patch({ notifications: $event })" />
      <q-toggle :model-value="s.hardwareAcceleration" dark color="primary" label="GPU acceleration (uses ~60 MB more; applies at the next start)" @update:model-value="patch({ hardwareAcceleration: $event })" />
    </section>
    <section class="panel">
      <h2>Hotkeys</h2>
      <p class="dim">Electron accelerators, e.g. Super+Alt+P. On Wayland, global shortcuts depend on the compositor: bind <code>pawn-desktop --toggle-recording</code> there if these don't fire.</p>
      <p v-if="s.hotkeyErrors?.length" class="err">Not registered: {{ s.hotkeyErrors.join(", ") }}</p>
      <div class="ds-keys">
        <label>Show / hide HUD</label>
        <q-input dark dense outlined square :model-value="s.hotkeys.toggleHud" @change="patch({ hotkeys: { ...s.hotkeys, toggleHud: ($event.target as HTMLInputElement).value } })" />
        <label>Start / stop recording</label>
        <q-input dark dense outlined square :model-value="s.hotkeys.toggleRecording" @change="patch({ hotkeys: { ...s.hotkeys, toggleRecording: ($event.target as HTMLInputElement).value } })" />
        <label>Pause wake word</label>
        <q-input dark dense outlined square :model-value="s.hotkeys.pauseWake" @change="patch({ hotkeys: { ...s.hotkeys, pauseWake: ($event.target as HTMLInputElement).value } })" />
      </div>
    </section>
    <section class="panel">
      <h2>Services</h2>
      <q-toggle :model-value="s.manageServices" dark color="primary" label="Start the assistant and recorder services with the app (systemd --user)" @update:model-value="patch({ manageServices: $event })" />
      <dl>
        <template v-for="(state, name) in services" :key="name">
          <dt>{{ name }}</dt>
          <dd>
            {{ state }}
            <button type="button" class="hud-btn" @click="svc(name as 'assistant' | 'recorder', 'restart')">Restart</button>
          </dd>
        </template>
      </dl>
    </section>
  </div>
  <p v-else class="dim">Only available in the PAWN desktop app.</p>
</template>

<style scoped>
.ds {
  display: grid;
  gap: 0.8rem;
  max-width: 48rem;
  overflow-y: auto;
  max-height: 100%;
}
.ds .panel {
  display: grid;
  gap: 0.4rem;
}
.dim {
  color: var(--muted);
  font-size: 0.74rem;
  margin: 0;
}
code {
  color: var(--cyan);
}
.err {
  color: var(--fault);
  font-size: 0.74rem;
  margin: 0;
}
.ds-keys {
  display: grid;
  grid-template-columns: 12rem 1fr;
  gap: 0.4rem 1rem;
  align-items: center;
  font-size: 0.8rem;
}
dd {
  display: flex;
  align-items: center;
  gap: 0.6rem;
}
</style>
