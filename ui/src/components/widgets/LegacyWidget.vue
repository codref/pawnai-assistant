<script setup lang="ts">
// Hosts a third-party plugin's PawnWidgets renderer (lib/legacyWidgets.ts).
import { onBeforeUnmount, onMounted, ref, watch } from "vue";
import { legacyKind, legacyReady, type LegacyInstance } from "@/lib/legacyWidgets";
import KvWidget from "./KvWidget.vue";
import type { WidgetProps } from "./types";

const props = defineProps<WidgetProps>();
const body = ref<HTMLElement | null>(null);
const fallback = ref(false);
let inst: LegacyInstance | null = null;
let alive = true;

onMounted(async () => {
  await legacyReady();
  if (!alive) return;
  const def = legacyKind(props.entry.kind);
  if (!def || !body.value) {
    fallback.value = true;
    return;
  }
  try {
    inst =
      def.mount(body.value, props.entry.data, {
        win: { id: props.entry.id },
        now: props.api.now,
        action: props.api.action,
        close: props.api.close,
        setStatus: props.api.setStatus,
        flash: props.api.flash,
      }) || null;
  } catch (e) {
    console.error("widget mount failed", props.entry.kind, e);
    fallback.value = true;
  }
});

watch(
  () => props.entry.rev,
  () => inst?.update?.(props.entry.data, props.entry.changed ?? props.entry.data),
);

onBeforeUnmount(() => {
  alive = false;
  try {
    inst?.unmount?.();
  } catch (e) {
    console.error(e);
  }
});
</script>

<template>
  <KvWidget v-if="fallback" :entry="entry" :api="api" />
  <div v-else ref="body" />
</template>
