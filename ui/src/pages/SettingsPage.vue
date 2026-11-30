<script setup lang="ts">
// /settings: PAWN's configuration, recorder included (and the desktop app's own, when
// running inside it). /settings/recorder opens the Recorder group. Esc or ◂ HUD goes back.
import { computed, onBeforeUnmount, onMounted } from "vue";
import { useRoute, useRouter } from "vue-router";
import SettingsForm from "@/components/settings/SettingsForm.vue";
import StateChip from "@/components/StateChip.vue";
import { desktopBridge } from "@/lib/desktop";

const route = useRoute();
const router = useRouter();
const tabs = computed(() => [
  { id: "assistant", label: "PAWN" },
  ...(desktopBridge() ? [{ id: "desktop", label: "Desktop" }] : []),
]);
const tab = computed(() => (tabs.value.some((t) => t.id === route.params.tab) ? String(route.params.tab) : "assistant"));
// Old links to the separate recorder tab land on its sections.
const focus = computed(() => (route.params.tab === "recorder" ? "commands.recorder" : ""));

function go(id: string) {
  void router.replace(`/settings/${id}`);
}

function onKey(ev: KeyboardEvent) {
  const t = ev.target as HTMLElement | null;
  if (ev.key === "Escape" && !(t && /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)) && !document.querySelector(".q-dialog")) {
    void router.push("/");
  }
}
onMounted(() => document.addEventListener("keydown", onKey));
onBeforeUnmount(() => document.removeEventListener("keydown", onKey));
</script>

<template>
  <div class="sp">
    <header class="sp-mast">
      <button type="button" class="hud-btn" @click="router.push('/')">◂ HUD</button>
      <h1>PAWN <span>// settings</span></h1>
      <nav class="sp-tabs" role="tablist">
        <button v-for="t in tabs" :key="t.id" type="button" role="tab" class="sp-tab" :aria-selected="tab === t.id" @click="go(t.id)">{{ t.label }}</button>
      </nav>
      <StateChip />
    </header>
    <main class="sp-main">
      <DesktopSettings v-if="tab === 'desktop'" />
      <SettingsForm v-else :key="tab" daemon="assistant" :focus="focus" />
    </main>
  </div>
</template>

<script lang="ts">
import { defineAsyncComponent } from "vue";
export default {
  components: { DesktopSettings: defineAsyncComponent(() => import("@/components/settings/DesktopSettings.vue")) },
};
</script>

<style scoped>
.sp {
  display: grid;
  grid-template-rows: auto minmax(0, 1fr);
  height: 100vh;
  padding: 1rem 1.5rem 1rem;
  gap: 1rem;
}
.sp-mast {
  display: flex;
  align-items: center;
  gap: 1.25rem;
  flex-wrap: wrap;
  border-bottom: 1px solid var(--cyan-dim);
  padding-bottom: 0.75rem;
}
h1 {
  margin: 0;
  font-family: var(--font-display);
  font-weight: 700;
  font-size: 1.6rem;
  letter-spacing: 0.18em;
  color: var(--cyan);
  text-shadow: 0 0 18px rgba(61, 231, 255, 0.3);
}
h1 span {
  font-size: 0.8rem;
  color: var(--muted);
  letter-spacing: 0.2em;
}
.sp-tabs {
  display: flex;
  gap: 0.25rem;
  margin-left: auto;
}
.sp-tab {
  font: inherit;
  font-size: 0.75rem;
  letter-spacing: 0.2em;
  text-transform: uppercase;
  padding: 0.4rem 0.9rem;
  color: var(--muted);
  background: none;
  border: 0;
  border-bottom: 2px solid transparent;
  cursor: pointer;
}
.sp-tab[aria-selected="true"] {
  color: var(--amber);
  border-bottom-color: var(--amber);
}
.sp-tab:hover,
.sp-tab:focus-visible {
  color: var(--cyan);
  outline: none;
}
.sp-main {
  min-height: 0;
}
</style>
