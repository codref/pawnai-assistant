<script setup lang="ts">
// Schema-driven settings: navigate sections, edit, review the diff, save (comments in
// the YAML are kept), then apply: live fields at once, recorder.* (NEXT SESSION) when
// the recorder reloads (at once, or when the running take stops), the rest after a
// restart (button).
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from "vue";
import { Dialog, Notify } from "quasar";
import { socket } from "@/api/socket";
import { errorText } from "@/api/http";
import { settingsApi, type CheckResult, type Daemon, type FieldSpec, type SectionSpec, type SettingsDoc } from "@/api/settings";
import { storedRef } from "@/lib/prefs";
import { useRecorder } from "@/stores/recorder";
import FieldInput from "./FieldInput.vue";

const props = defineProps<{ daemon: Daemon; focus?: string }>();
const rec = useRecorder();

const doc = ref<SettingsDoc | null>(null);
const loadError = ref("");
const loading = ref(false);
const edits = reactive(new Map<string, unknown>());
const resets = reactive(new Set<string>());
const errors = ref<Record<string, string>>({});
const query = ref("");
const advanced = storedRef("pawn.settings.advanced", false);
const review = ref<CheckResult | null>(null);
const saving = ref(false);
const restarting = ref(false);
const glitch = ref(0);
const s3Note = ref("");

async function load() {
  loading.value = true;
  loadError.value = "";
  try {
    const first = !doc.value;
    doc.value = await settingsApi.get(props.daemon);
    if (first && props.focus) void nextTick(() => jump(props.focus as string));
  } catch (e) {
    loadError.value = errorText(e);
    doc.value = null;
  } finally {
    loading.value = false;
  }
}
void load();

const fieldIndex = computed(() => {
  const m = new Map<string, FieldSpec>();
  for (const s of doc.value?.schema.sections ?? []) for (const f of s.fields) m.set(f.path, f);
  return m;
});

function current(path: string): unknown {
  if (edits.has(path)) return edits.get(path);
  if (resets.has(path)) return fieldIndex.value.get(path)?.default;
  return doc.value?.values[path]?.value;
}
const isSet = (path: string) => !resets.has(path) && (edits.has(path) || !!doc.value?.values[path]?.set);
const dirty = (path: string) => edits.has(path) || resets.has(path);
const dirtyCount = computed(() => edits.size + resets.size);

let validateTimer: ReturnType<typeof setTimeout> | null = null;
function scheduleValidate() {
  if (validateTimer) clearTimeout(validateTimer);
  validateTimer = setTimeout(async () => {
    if (!dirtyCount.value) {
      errors.value = {};
      return;
    }
    try {
      errors.value = (await settingsApi.validate(props.daemon, payload())).errors;
    } catch {
      /* offline: the save will say */
    }
  }, 250);
}

function set(path: string, value: unknown) {
  edits.set(path, value);
  resets.delete(path);
  scheduleValidate();
}

function resetToDefault(path: string) {
  edits.delete(path);
  if (doc.value?.values[path]?.set) resets.add(path);
  scheduleValidate();
}

function undo(path: string) {
  edits.delete(path);
  resets.delete(path);
  scheduleValidate();
}

function discard() {
  edits.clear();
  resets.clear();
  errors.value = {};
}

function payload() {
  return { changes: Object.fromEntries(edits), reset: [...resets] };
}

async function openReview() {
  try {
    review.value = await settingsApi.validate(props.daemon, payload());
    errors.value = review.value.errors;
  } catch (e) {
    Notify.create({ type: "negative", message: errorText(e) });
  }
}

async function save() {
  saving.value = true;
  try {
    const res = await settingsApi.save(props.daemon, payload());
    review.value = null;
    discard();
    glitch.value++;
    if (res.saved && res.apply?.next_session?.length) {
      Notify.create({
        type: "info",
        message: "Recorder settings saved",
        caption: rec.recording ? "applied when the current take stops" : "the recorder reloads now",
      });
    }
    await load();
  } catch (e) {
    Notify.create({ type: "negative", message: "Not saved", caption: errorText(e) });
  } finally {
    saving.value = false;
  }
}

function revert() {
  Dialog.create({
    title: "Revert last save?",
    message: "Restores the file as it was before the last save from here.",
    dark: true,
    cancel: true,
  }).onOk(async () => {
    try {
      await settingsApi.revert(props.daemon);
      discard();
      await load();
      Notify.create({ type: "info", message: "Reverted" });
    } catch (e) {
      Notify.create({ type: "negative", message: errorText(e) });
    }
  });
}

async function restart() {
  restarting.value = true;
  try {
    await settingsApi.restart();
  } catch (e) {
    restarting.value = false;
    Notify.create({ type: "negative", message: errorText(e) });
  }
}
// The socket drops while `serve` re-executes and comes back with the new settings.
const stopWatch = watch(socket.connected, (up, was) => {
  if (restarting.value && up && !was) {
    restarting.value = false;
    void load();
    Notify.create({ type: "positive", message: "PAWN restarted" });
  }
});
onBeforeUnmount(stopWatch);

async function testS3() {
  s3Note.value = "testing…";
  const changes = Object.fromEntries([...edits].filter(([p]) => p.startsWith("recorder.s3.")));
  try {
    const r = await settingsApi.testS3(changes);
    s3Note.value = r.ok ? `✓ bucket ${r.bucket} reachable` : `✕ ${r.error}`;
  } catch (e) {
    s3Note.value = `✕ ${errorText(e)}`;
  }
}

// ---------------------------------------------------------------- filtering / nav

const q = computed(() => query.value.trim().toLowerCase());
function visibleFields(s: SectionSpec): FieldSpec[] {
  return s.fields.filter((f) => {
    if (f.advanced && !advanced.value && !dirty(f.path) && !q.value) return false;
    if (!q.value) return true;
    return `${f.path} ${f.label} ${f.help}`.toLowerCase().includes(q.value);
  });
}
const sections = computed(() => (doc.value?.schema.sections ?? []).filter((s) => visibleFields(s).length));
const groups = computed(() => {
  const out: { name: string; sections: SectionSpec[] }[] = [];
  for (const s of sections.value) {
    const g = out.find((x) => x.name === s.group) ?? out[out.push({ name: s.group, sections: [] }) - 1];
    g.sections.push(s);
  }
  return out;
});
const sectionDirty = (s: SectionSpec) => s.fields.some((f) => dirty(f.path));
const sectionErrors = (s: SectionSpec) => s.fields.some((f) => errors.value[f.path]);

function jump(path: string) {
  document.getElementById(`sec-${path}`)?.scrollIntoView({ behavior: "smooth", block: "start" });
}

const restartPending = computed(() => doc.value?.restart_pending ?? []);
const recorderDirty = computed(() => [...edits.keys(), ...resets].some((p) => p.startsWith("recorder.")));
const overridden = computed(() => new Set(doc.value?.overridden ?? []));
const applyLabel = { live: "LIVE", restart: "RESTART", next_session: "NEXT SESSION" } as const;
const fmt = (v: unknown) => (v === null || v === undefined ? "∅" : typeof v === "object" ? JSON.stringify(v) : String(v));

function onBeforeUnload(e: BeforeUnloadEvent) {
  if (dirtyCount.value) e.preventDefault();
}
window.addEventListener("beforeunload", onBeforeUnload);
onBeforeUnmount(() => window.removeEventListener("beforeunload", onBeforeUnload));
defineExpose({ dirtyCount, discard });
</script>

<template>
  <div class="sf" :class="{ glitch: glitch }" :key="glitch">
    <div v-if="loading && !doc" class="sf-msg">loading…</div>
    <div v-else-if="loadError" class="sf-msg err">
      <p>Settings unavailable: {{ loadError }}</p>
      <button type="button" class="hud-btn" @click="load">Retry</button>
    </div>
    <template v-else-if="doc">
      <aside class="sf-nav">
        <q-input v-model="query" dark dense outlined square placeholder="search settings" clearable class="sf-search" />
        <q-toggle v-model="advanced" dark dense size="sm" color="primary" label="advanced" class="sf-adv" />
        <nav>
          <div v-for="g in groups" :key="g.name" class="sf-group">
            <h4>{{ g.name }}</h4>
            <button
              v-for="s in g.sections"
              :key="s.path"
              type="button"
              class="sf-link"
              :class="{ dirty: sectionDirty(s), bad: sectionErrors(s) }"
              @click="jump(s.path)"
            >
              {{ s.title }}
            </button>
          </div>
        </nav>
        <p class="sf-file" :title="doc.path">{{ doc.exists ? "" : "new · " }}{{ doc.path }}</p>
        <button v-if="doc.can_revert" type="button" class="hud-btn" @click="revert">Revert last save</button>
      </aside>

      <div class="sf-body">
        <div v-if="restartPending.length" class="sf-banner">
          <span>{{ restartPending.length }} saved change{{ restartPending.length > 1 ? "s" : "" }} wait for a restart: {{ restartPending.join(", ") }}</span>
          <button type="button" class="hud-btn" :disabled="restarting" @click="restart">{{ restarting ? "Restarting…" : "Restart PAWN" }}</button>
        </div>
        <div v-if="rec.recording && recorderDirty" class="sf-banner">
          <span>A take is running: recorder changes apply when it stops (the recorder then reloads by itself).</span>
        </div>

        <section v-for="s in sections" :id="`sec-${s.path}`" :key="s.path" class="panel sf-sec">
          <header>
            <h2>{{ s.title }}</h2>
            <span class="sf-path">{{ s.path }}</span>
            <template v-if="s.path === 'recorder.s3'">
              <button type="button" class="hud-btn" @click="testS3">Test connection</button>
              <span class="sf-s3">{{ s3Note }}</span>
            </template>
          </header>
          <p v-if="s.help" class="sf-help">{{ s.help }}</p>
          <div v-for="f in visibleFields(s)" :key="f.path" class="sf-row" :class="{ dirty: dirty(f.path), bad: errors[f.path] }">
            <div class="sf-label">
              <label>{{ f.label }}</label>
              <span class="sf-apply" :data-apply="f.apply">{{ applyLabel[f.apply] }}</span>
              <span v-if="!isSet(f.path)" class="sf-default">default</span>
              <span v-if="overridden.has(f.path)" class="sf-override" title="Set on the command line: the file value applies only without that flag">CLI</span>
            </div>
            <div class="sf-input">
              <FieldInput :field="f" :value="current(f.path)" :secret-set="doc.values[f.path]?.set" @update="set(f.path, $event)" />
              <div class="sf-row-ctl">
                <button v-if="dirty(f.path)" type="button" class="sf-mini" title="Undo this edit" @click="undo(f.path)">↺</button>
                <button v-if="isSet(f.path) && f.kind !== 'secret'" type="button" class="sf-mini" title="Back to the default (removes the key)" @click="resetToDefault(f.path)">⌫</button>
              </div>
            </div>
            <p v-if="errors[f.path]" class="sf-error">{{ errors[f.path] }}</p>
            <p v-else-if="f.help" class="sf-fhelp">{{ f.help }}</p>
          </div>
        </section>
        <div class="sf-spacer" />
      </div>

      <footer v-if="dirtyCount" class="sf-bar">
        <span>{{ dirtyCount }} unsaved change{{ dirtyCount > 1 ? "s" : "" }}</span>
        <button type="button" class="hud-btn" @click="discard">Discard</button>
        <button type="button" class="hud-btn primary" :disabled="Object.keys(errors).length > 0" @click="openReview">Review &amp; save</button>
      </footer>

      <q-dialog :model-value="!!review" @update:model-value="review = null">
        <div v-if="review" class="panel sf-review" role="dialog" aria-label="Review changes">
          <h2>Patch · {{ daemon }}</h2>
          <p v-if="!review.diff.length" class="dim">Nothing changes: the file already has these values.</p>
          <table v-else>
            <tr v-for="d in review.diff" :key="d.path">
              <th>{{ d.path }}</th>
              <td class="old">{{ fmt(d.old) }}</td>
              <td>→</td>
              <td class="new">{{ d.reset ? `default (${fmt(d.new)})` : fmt(d.new) }}</td>
              <td><span class="sf-apply" :data-apply="fieldIndex.get(d.path)?.apply">{{ applyLabel[fieldIndex.get(d.path)?.apply ?? "restart"] }}</span></td>
            </tr>
          </table>
          <p v-if="Object.keys(review.errors).length" class="sf-error">{{ Object.entries(review.errors).map(([k, v]) => `${k}: ${v}`).join(" · ") }}</p>
          <div class="sf-review-ctl">
            <button type="button" class="hud-btn" @click="review = null">Back</button>
            <button type="button" class="hud-btn primary" :disabled="!review.ok || !review.diff.length || saving" @click="save">{{ saving ? "Writing…" : "Write config" }}</button>
          </div>
        </div>
      </q-dialog>
    </template>
    <div v-if="restarting" class="sf-overlay" role="status">RESTARTING PAWN…</div>
  </div>
</template>

<style scoped>
.sf {
  position: relative;
  display: grid;
  grid-template-columns: 15rem minmax(0, 1fr);
  gap: 1rem;
  min-height: 0;
  height: 100%;
}
.sf.glitch {
  animation: wm-in 280ms steps(7, end);
}
.sf-msg {
  grid-column: 1 / -1;
  padding: 2rem;
  color: var(--muted);
}
.sf-msg.err p:first-child {
  color: var(--fault);
}
.dim {
  color: var(--muted);
}
code {
  color: var(--cyan);
}
.sf-nav {
  display: flex;
  flex-direction: column;
  gap: 0.6rem;
  min-height: 0;
  overflow-y: auto;
}
.sf-adv {
  font-size: 0.72rem;
  color: var(--muted);
}
.sf-group h4 {
  margin: 0.6rem 0 0.25rem;
  font-family: var(--font-display);
  font-size: 0.62rem;
  letter-spacing: 0.22em;
  color: var(--amber);
  text-transform: uppercase;
}
.sf-link {
  display: block;
  width: 100%;
  text-align: left;
  font: inherit;
  font-size: 0.8rem;
  padding: 0.25rem 0.5rem;
  color: var(--text);
  background: none;
  border: 0;
  border-left: 2px solid var(--line);
  cursor: pointer;
}
.sf-link:hover,
.sf-link:focus-visible {
  border-left-color: var(--cyan);
  color: var(--cyan);
  outline: none;
}
.sf-link.dirty {
  border-left-color: var(--amber);
}
.sf-link.dirty::after {
  content: " ●";
  color: var(--amber);
}
.sf-link.bad {
  border-left-color: var(--fault);
  color: var(--fault);
}
.sf-file {
  margin: auto 0 0;
  font-size: 0.64rem;
  color: var(--muted);
  word-break: break-all;
}
.sf-body {
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
  display: grid;
  align-content: start;
  gap: 0.8rem;
  padding-right: 0.4rem;
}
.sf-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
  padding: 0.5rem 0.8rem;
  border: 1px solid var(--amber);
  color: var(--amber);
  background: rgba(255, 176, 32, 0.06);
  font-size: 0.78rem;
  clip-path: var(--chamfer-sm);
}
.sf-sec header {
  display: flex;
  align-items: baseline;
  gap: 0.75rem;
  flex-wrap: wrap;
}
.sf-sec header h2 {
  margin: 0;
}
.sf-path {
  font-size: 0.64rem;
  color: var(--muted);
}
.sf-s3 {
  font-size: 0.72rem;
  color: var(--cyan);
}
.sf-help {
  margin: 0.35rem 0 0.2rem;
  color: var(--muted);
  font-size: 0.74rem;
}
.sf-row {
  display: grid;
  grid-template-columns: minmax(10rem, 14rem) minmax(0, 1fr);
  gap: 0.15rem 1rem;
  padding: 0.55rem 0 0.55rem 0.6rem;
  border-top: 1px solid var(--line);
  border-left: 2px solid transparent;
}
.sf-row.dirty {
  border-left-color: var(--amber);
}
.sf-row.bad {
  border-left-color: var(--fault);
}
.sf-label {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.35rem;
  font-size: 0.8rem;
}
.sf-label label {
  color: var(--text);
}
.sf-apply {
  font-size: 0.55rem;
  letter-spacing: 0.16em;
  padding: 0 0.3rem;
  border: 1px solid var(--line);
  color: var(--muted);
}
.sf-apply[data-apply="live"] {
  color: var(--speak);
  border-color: rgba(125, 255, 176, 0.35);
}
.sf-apply[data-apply="restart"] {
  color: var(--amber);
  border-color: rgba(255, 176, 32, 0.35);
}
.sf-apply[data-apply="next_session"] {
  color: var(--rec);
  border-color: rgba(255, 45, 85, 0.35);
}
.sf-default {
  font-size: 0.6rem;
  color: var(--muted);
  font-style: italic;
}
.sf-override {
  font-size: 0.55rem;
  padding: 0 0.3rem;
  color: var(--think);
  border: 1px solid rgba(199, 125, 255, 0.4);
}
.sf-input {
  display: flex;
  align-items: flex-start;
  gap: 0.5rem;
  min-width: 0;
}
.sf-input > :first-child {
  flex: 1;
  min-width: 0;
}
.sf-input :deep(.q-field),
.sf-input :deep(.q-field__native) {
  min-width: 0;
}
.sf-input :deep(.q-field__native > span) {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.sf-row-ctl {
  display: flex;
  gap: 0.2rem;
}
.sf-mini {
  font: inherit;
  width: 1.6rem;
  height: 1.6rem;
  color: var(--muted);
  background: var(--well);
  border: 1px solid var(--line);
  cursor: pointer;
}
.sf-mini:hover {
  color: var(--cyan);
  border-color: var(--cyan);
}
.sf-fhelp,
.sf-error {
  grid-column: 2;
  margin: 0;
  font-size: 0.7rem;
  color: var(--muted);
}
.sf-error {
  color: var(--fault);
}
.sf-spacer {
  height: 4rem;
}
.sf-bar {
  position: absolute;
  left: 16rem;
  right: 0.4rem;
  bottom: 0;
  display: flex;
  align-items: center;
  gap: 0.6rem;
  justify-content: flex-end;
  padding: 0.55rem 0.8rem;
  background: #071119f2;
  border: 1px solid var(--amber);
  color: var(--amber);
  font-size: 0.8rem;
  clip-path: var(--chamfer-sm);
  animation: fade-in 160ms ease-out;
}
.sf-bar span {
  margin-right: auto;
}
.hud-btn.primary {
  color: var(--void);
  background: var(--cyan);
  border-color: var(--cyan);
}
.sf-review {
  min-width: min(44rem, 92vw);
  max-width: 92vw;
  background: #071119f8;
}
.sf-review table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.78rem;
}
.sf-review th {
  text-align: left;
  color: var(--text);
  font-weight: normal;
  padding: 0.3rem 0.5rem 0.3rem 0;
}
.sf-review td {
  padding: 0.3rem 0.4rem;
  word-break: break-word;
}
.sf-review .old {
  color: var(--muted);
  text-decoration: line-through;
}
.sf-review .new {
  color: var(--cyan);
}
.sf-review-ctl {
  display: flex;
  justify-content: flex-end;
  gap: 0.5rem;
  margin-top: 0.8rem;
}
.sf-overlay {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  background: rgba(5, 8, 12, 0.85);
  color: var(--amber);
  font-family: var(--font-display);
  letter-spacing: 0.3em;
  animation: pulse 0.9s ease-in-out infinite;
}
@media (max-width: 900px) {
  .sf {
    grid-template-columns: minmax(0, 1fr);
  }
  .sf-nav {
    max-height: none;
  }
  .sf-row {
    grid-template-columns: minmax(0, 1fr);
  }
  .sf-fhelp,
  .sf-error {
    grid-column: 1;
  }
  .sf-bar {
    left: 0;
  }
}
</style>
