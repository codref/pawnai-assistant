<script setup lang="ts">
// The old dock's numbers. Mounted only while open; holds the fast meter meanwhile.
import { computed, onBeforeUnmount, onMounted } from "vue";
import { socket } from "@/api/socket";
import { toggleWake } from "@/lib/wake";
import { useTelemetry } from "@/stores/telemetry";
import GainControl from "./GainControl.vue";
import Sparkline from "./Sparkline.vue";

const tel = useTelemetry();
onMounted(() => socket.holdFastMeter("telemetry", true));
onBeforeUnmount(() => socket.holdFastMeter("telemetry", false));

const m = computed(() => tel.meter);
const s = computed(() => tel.status);
const fx = (v: number | undefined | null, d = 1) => (v == null ? "—" : Number(v).toFixed(d));
const resident = (v: unknown) => (v ? "resident" : "cold");
const rmsPct = computed(() => (m.value ? Math.max(0, Math.min(100, ((m.value.rms_db + 60) / 50) * 100)) : 0));
</script>

<template>
  <section class="panel">
    <h2>signal</h2>
    <dl>
      <dt>device</dt>
      <dd>{{ s.device_name || "—" }}</dd>
      <dt>rate</dt>
      <dd>{{ s.sample_rate ? `${s.sample_rate} Hz` : "—" }}</dd>
      <dt>overruns</dt>
      <dd>{{ s.overruns ?? 0 }}</dd>
      <dt>rms</dt>
      <dd>{{ fx(m?.rms_db) }} dBFS</dd>
      <dt>peak</dt>
      <dd :class="{ hot: (m?.peak_db ?? -120) >= -1 }">{{ fx(m?.peak_db) }} dBFS</dd>
    </dl>
    <div class="bar-wrap" title="RMS"><div class="bar" :style="{ transform: `scaleX(${rmsPct / 100})` }" /></div>
    <GainControl />
  </section>

  <section class="panel">
    <h2>wake</h2>
    <dl>
      <dt>model</dt>
      <dd>{{ tel.wakeModel }}</dd>
      <dt>score</dt>
      <dd>{{ fx(m?.wake_score, 3) }}</dd>
      <dt>threshold</dt>
      <dd>{{ fx(tel.wakeThreshold, 3) }}</dd>
    </dl>
    <Sparkline />
    <button type="button" class="hud-btn wake-pause" :aria-pressed="!!s.wake_paused" @click="toggleWake()">{{ s.wake_paused ? "Resume wake word" : "Pause wake word" }}<kbd>P</kbd></button>
  </section>

  <section class="panel">
    <h2>utterance</h2>
    <dl>
      <dt>vad</dt>
      <dd>{{ fx(m?.vad_prob, 3) }}</dd>
      <dt>silence</dt>
      <dd>{{ m?.silence_ms ?? 0 }} ms</dd>
      <dt>state dwell</dt>
      <dd>{{ m?.since_ms ?? 0 }} ms</dd>
      <dt>whisper</dt>
      <dd>{{ resident(s.whisper_resident) }}</dd>
      <dt>last dur</dt>
      <dd>{{ tel.lastUtterance ? `${tel.lastUtterance.duration_ms} ms` : "—" }}</dd>
      <dt>infer</dt>
      <dd>{{ tel.lastUtterance ? `${tel.lastUtterance.infer_ms} ms` : "—" }}</dd>
      <dt>rtf</dt>
      <dd>{{ tel.lastUtterance?.rtf ?? "—" }}</dd>
      <dt>rss</dt>
      <dd>{{ s.rss_mb != null ? `${s.rss_mb} MB` : "—" }}</dd>
      <dt>queue</dt>
      <dd>{{ m?.queue_depth ?? 0 }}</dd>
    </dl>
  </section>

  <section class="panel">
    <h2>command</h2>
    <dl>
      <dt>intent</dt>
      <dd>{{ tel.lastIntent?.intent ?? "—" }}</dd>
      <dt>via</dt>
      <dd>{{ tel.lastIntent?.source ?? "—" }}</dd>
      <dt>parse</dt>
      <dd>{{ tel.lastIntent ? `${tel.lastIntent.parse_ms} ms` : "—" }}</dd>
      <dt>tts</dt>
      <dd>{{ tel.ttsMs != null ? `${tel.ttsMs} ms` : "—" }}</dd>
      <dt>llm</dt>
      <dd>{{ resident(s.llm_resident) }}</dd>
      <dt>voice</dt>
      <dd>{{ resident(s.tts_resident) }}</dd>
    </dl>
  </section>
</template>

<style scoped>
.wake-pause {
  margin-top: 0.5rem;
  width: 100%;
}
.bar-wrap {
  margin-top: 0.6rem;
  height: 6px;
  background: #041018;
  border: 1px solid var(--cyan-dim);
  overflow: hidden;
}
.bar {
  height: 100%;
  width: 100%;
  transform-origin: left;
  background: linear-gradient(90deg, var(--cyan-dim), var(--cyan));
  transition: transform 80ms linear;
}
</style>
