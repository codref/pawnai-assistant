<script setup lang="ts">
import { computed } from "vue";
import { useWidgets } from "@/stores/widgets";
import { useWindows } from "@/stores/windows";
import LegacyWidget from "./LegacyWidget.vue";
import { nativeWidgets } from "./registry";
import type { WidgetApi } from "./types";

const props = defineProps<{ id: string }>();
const widgets = useWidgets();
const wm = useWindows();

const entry = computed(() => widgets.entries.get(props.id));
const native = computed(() => (entry.value ? nativeWidgets[entry.value.kind] : undefined));
const api: WidgetApi = {
  id: props.id,
  now: () => widgets.now(),
  action: (name, data) => widgets.action(props.id, name, data),
  close: () => wm.close(props.id, "user"),
  setStatus: (text) => wm.setSub(props.id, text || ""),
  flash: () => wm.flash(props.id),
};
</script>

<template>
  <template v-if="entry">
    <component :is="native" v-if="native" :entry="entry" :api="api" />
    <LegacyWidget v-else :entry="entry" :api="api" />
  </template>
</template>
