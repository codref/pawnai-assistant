<script setup lang="ts">
import type { WidgetProps } from "./types";

defineProps<WidgetProps>();
</script>

<template>
  <p class="wg-text">{{ entry.data.text || "" }}</p>
</template>
