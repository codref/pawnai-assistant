<script setup lang="ts">
// One settings value, rendered by kind (configui/spec.py KINDS). Custom widgets
// (wake threshold, voice, audio device, commands) are chosen by field.widget.
import { computed, ref } from "vue";
import type { FieldSpec } from "@/api/settings";
import { useCommands } from "@/stores/commands";
import AudioDeviceField from "./AudioDeviceField.vue";
import ModelCatalogField from "./ModelCatalogField.vue";
import VoiceField from "./VoiceField.vue";
import WakeThresholdField from "./WakeThresholdField.vue";

const props = defineProps<{ field: FieldSpec; value: unknown; secretSet?: boolean; disabled?: boolean }>();
const emit = defineEmits<{ update: [value: unknown] }>();
const commands = useCommands();

const f = computed(() => props.field);
const isNull = computed(() => props.value === null || props.value === undefined);
const numeric = computed(() => f.value.kind === "int" || f.value.kind === "float");
const hasRange = computed(() => numeric.value && f.value.min != null && f.value.max != null);
const replacing = ref(false);
const secretDraft = ref("");

function setNum(v: string | number | null) {
  if (v === "" || v === null) return emit("update", f.value.nullable ? null : f.value.default);
  const n = Number(v);
  emit("update", Number.isFinite(n) ? n : v);
}

const options = computed(() =>
  (f.value.options ?? []).map((o) => ({ label: String(o), value: o })),
);
const listValue = computed<string[]>(() => (Array.isArray(props.value) ? (props.value as string[]) : []));
const listAll = computed(() => props.value === "all");
const commandOptions = computed(() => commands.list.filter((c) => !c.core).map((c) => c.name));

const mapRows = computed(() => Object.entries((props.value as Record<string, string>) || {}));
function setMap(rows: [string, string][]) {
  emit("update", Object.fromEntries(rows));
}
function mapEdit(i: number, col: 0 | 1, v: string) {
  const rows = mapRows.value.map((r) => [...r] as [string, string]);
  rows[i][col] = v;
  setMap(rows);
}
function mapAdd() {
  setMap([...mapRows.value, ["", ""]]);
}
function mapDel(i: number) {
  setMap(mapRows.value.filter((_, j) => j !== i));
}

function toggleNull(on: boolean) {
  emit("update", on ? null : f.value.default ?? (numeric.value ? f.value.min ?? 0 : ""));
}
function saveSecret() {
  emit("update", secretDraft.value);
  replacing.value = false;
  secretDraft.value = "";
}
</script>

<template>
  <div class="fi" :class="`k-${f.kind}`">
    <!-- custom widgets -->
    <WakeThresholdField v-if="f.widget === 'wake-threshold'" :field="f" :value="Number(value)" @update="emit('update', $event)" />
    <AudioDeviceField v-else-if="f.widget === 'audio-device'" :value="value as number | string | null" @update="emit('update', $event)" />
    <VoiceField v-else-if="f.widget === 'voice'" :value="String(value ?? '')" @update="emit('update', $event)" />
    <ModelCatalogField v-else-if="f.widget === 'model-catalog'" :value="String(value ?? '')" @update="emit('update', $event)" />

    <!-- nullable: an "auto/default/off" switch in front of the input -->
    <template v-else>
      <q-toggle
        v-if="f.nullable && f.kind !== 'bool'"
        dense
        dark
        size="sm"
        color="primary"
        :model-value="isNull"
        :label="f.null_label || 'unset'"
        class="fi-null"
        @update:model-value="toggleNull"
      />
      <template v-if="!(f.nullable && isNull && f.kind !== 'bool')">
        <q-toggle v-if="f.kind === 'bool'" dense dark color="primary" :model-value="Boolean(value)" :disable="disabled" @update:model-value="emit('update', $event)" />

        <div v-else-if="numeric" class="fi-num">
          <q-slider
            v-if="hasRange"
            dark
            dense
            color="primary"
            :min="f.min!"
            :max="f.max!"
            :step="f.step ?? (f.kind === 'int' ? 1 : 0.01)"
            :model-value="Number(value ?? f.min)"
            :disable="disabled"
            @update:model-value="setNum"
          />
          <q-input
            dark
            dense
            outlined
            square
            type="number"
            class="fi-numbox"
            :min="f.min"
            :max="f.max"
            :step="f.step ?? (f.kind === 'int' ? 1 : 0.01)"
            :model-value="value as number"
            :suffix="f.unit"
            :disable="disabled"
            @update:model-value="setNum"
          />
        </div>

        <q-input v-else-if="f.kind === 'str'" dark dense outlined square :model-value="value as string" :disable="disabled" @update:model-value="emit('update', $event)" />
        <q-input v-else-if="f.kind === 'text'" dark dense outlined square autogrow type="textarea" :model-value="value as string" :disable="disabled" @update:model-value="emit('update', $event)" />

        <q-select
          v-else-if="f.kind === 'enum'"
          dark
          dense
          outlined
          square
          emit-value
          map-options
          :options="options"
          :model-value="value"
          :use-input="f.free"
          :new-value-mode="f.free ? 'add-unique' : undefined"
          :hide-dropdown-icon="false"
          input-debounce="0"
          :disable="disabled"
          @update:model-value="emit('update', $event)"
        />

        <div v-else-if="f.kind === 'list'" class="fi-list">
          <q-checkbox v-if="f.options?.includes('all')" dense dark :model-value="listAll" label="all" @update:model-value="emit('update', $event ? 'all' : [])" />
          <q-select
            v-if="!listAll"
            dark
            dense
            outlined
            square
            multiple
            use-chips
            use-input
            new-value-mode="add-unique"
            hide-dropdown-icon
            input-debounce="0"
            :options="f.widget === 'commands' ? commandOptions : []"
            :model-value="listValue"
            :disable="disabled"
            @update:model-value="emit('update', $event)"
          />
        </div>

        <div v-else-if="f.kind === 'map'" class="fi-map">
          <div v-for="([k, v], i) in mapRows" :key="i" class="fi-map-row">
            <q-input dark dense outlined square placeholder="name" :model-value="k" @update:model-value="mapEdit(i, 0, String($event ?? ''))" />
            <q-input dark dense outlined square placeholder="value" :model-value="v" @update:model-value="mapEdit(i, 1, String($event ?? ''))" />
            <button type="button" class="hud-btn danger" aria-label="Remove" @click="mapDel(i)">✕</button>
          </div>
          <button type="button" class="hud-btn" @click="mapAdd">+ add</button>
        </div>

        <div v-else-if="f.kind === 'secret'" class="fi-secret">
          <template v-if="!replacing">
            <span class="fi-secret-state">{{ typeof value === "string" ? (value ? "●●●● (unsaved)" : "cleared (unsaved)") : secretSet ? "●●●● set" : "not set" }}</span>
            <button type="button" class="hud-btn" @click="replacing = true">Replace</button>
            <button v-if="secretSet || value" type="button" class="hud-btn danger" @click="emit('update', '')">Clear</button>
          </template>
          <form v-else class="fi-secret-edit" @submit.prevent="saveSecret">
            <q-input v-model="secretDraft" dark dense outlined square type="password" autocomplete="new-password" autofocus />
            <button type="submit" class="hud-btn">Set</button>
            <button type="button" class="hud-btn" @click="replacing = false">Cancel</button>
          </form>
        </div>

        <q-input
          v-else-if="f.kind === 'device'"
          dark
          dense
          outlined
          square
          :model-value="value as string"
          @update:model-value="emit('update', $event)"
        />
      </template>
    </template>
  </div>
</template>

<style scoped>
.fi {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  flex-wrap: wrap;
  min-width: 0;
}
.fi > * {
  min-width: 0;
}
.fi-null {
  font-size: 0.72rem;
  color: var(--muted);
}
.fi-num {
  display: flex;
  align-items: center;
  gap: 0.9rem;
  flex: 1;
}
.fi-num .q-slider {
  flex: 1;
  min-width: 120px;
}
.fi-numbox {
  width: 8.5rem;
}
.k-str .q-field,
.k-text .q-field,
.k-enum .q-field,
.k-device .q-field,
.fi-list,
.fi-map {
  flex: 1;
}
.fi-list {
  display: flex;
  align-items: center;
  gap: 0.6rem;
}
.fi-list .q-field {
  flex: 1;
}
.fi-map {
  display: grid;
  gap: 0.35rem;
}
.fi-map-row {
  display: grid;
  grid-template-columns: 1fr 1fr auto;
  gap: 0.35rem;
}
.fi-map > .hud-btn {
  justify-self: start;
}
.fi-secret,
.fi-secret-edit {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  flex-wrap: wrap;
}
.fi-secret-state {
  color: var(--cyan);
  font-size: 0.8rem;
  letter-spacing: 0.1em;
}
</style>
