<script setup lang="ts">
// pawn-server model picker (catalog ids `provider@model`); free text when offline.
import { onMounted, ref } from "vue";
import { settingsApi } from "@/api/settings";
import { errorText } from "@/api/http";

defineProps<{ value: string }>();
const emit = defineEmits<{ update: [value: string] }>();
const options = ref<{ label: string; value: string }[]>([]);
const note = ref("");

onMounted(async () => {
  try {
    const res = await settingsApi.backendModels();
    options.value = [
      { label: "server default", value: "" },
      ...res.models.map((m) => ({ label: `${m.id}${m.id === res.default ? " · default" : ""}`, value: m.id })),
    ];
    if (!res.online) note.value = `catalog offline (${res.error ?? "unreachable"}): type a model id`;
  } catch (e) {
    note.value = errorText(e);
  }
});
</script>

<template>
  <div class="mc">
    <q-select dark dense outlined square emit-value map-options use-input new-value-mode="add-unique" input-debounce="0" :options="options" :model-value="value" @update:model-value="emit('update', String($event ?? ''))" />
    <p v-if="note" class="mc-note">{{ note }}</p>
  </div>
</template>

<style scoped>
.mc {
  flex: 1;
  display: grid;
  gap: 0.3rem;
}
.mc-note {
  margin: 0;
  font-size: 0.68rem;
  color: var(--muted);
}
</style>
