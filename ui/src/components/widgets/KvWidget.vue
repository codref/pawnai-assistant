<script setup lang="ts">
import { computed } from "vue";
import type { WidgetProps } from "./types";

const props = defineProps<WidgetProps>();
const rows = computed(() =>
  Object.entries(props.entry.data).filter(([, v]) => v != null && v !== "" && typeof v !== "object"),
);
</script>

<template>
  <dl class="wg-kv">
    <template v-for="[k, v] in rows" :key="k">
      <dt>{{ k.replace(/_/g, " ") }}</dt>
      <dd>{{ String(v) }}</dd>
    </template>
  </dl>
</template>
