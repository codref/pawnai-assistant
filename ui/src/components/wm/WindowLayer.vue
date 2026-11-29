<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useWindows } from "@/stores/windows";
import HudWindow from "./HudWindow.vue";

const wm = useWindows();
const layer = ref<HTMLElement | null>(null);
const minimized = computed(() => wm.wins.filter((w) => w.minimized && !w.closing));
const modal = computed(() => wm.wins.find((w) => w.modal && !w.closing && !w.minimized) ?? null);

let ro: ResizeObserver | null = null;
onMounted(() => {
  const el = layer.value!;
  const apply = () => {
    wm.layer.w = el.clientWidth;
    wm.layer.h = el.clientHeight;
  };
  ro = new ResizeObserver(apply);
  ro.observe(el);
  apply();
});
onBeforeUnmount(() => ro?.disconnect());
</script>

<template>
  <div ref="layer" class="wm-layer">
    <div v-if="modal" class="wm-backdrop" :style="{ zIndex: String(modal.z) }" @click="modal.closable && wm.close(modal.id, 'user')" />
    <HudWindow v-for="w in wm.wins" :key="w.uid" :win="w" />
  </div>
  <div class="wm-tray" aria-label="Minimized windows">
    <button
      v-for="w in minimized"
      :key="w.id"
      type="button"
      class="wm-chip"
      :class="{ alert: w.alert }"
      :aria-label="`Restore ${w.title}`"
      @click="wm.restore(w.id)"
    >
      <span class="idx">[{{ w.idx }}]</span><span class="ttl">{{ w.title }}</span><span class="sub">{{ w.sub }}</span>
    </button>
  </div>
</template>
