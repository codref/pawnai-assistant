// Live assistant state: the fast meter (frame-batched), the slow status, and the
// one-shot cues (beep, barge-in, fault) the presence orb replays.
import { defineStore } from "pinia";
import { computed, ref, shallowRef } from "vue";
import type { MeterMessage, PawnState, StatusMessage } from "@/api/protocol";

export const SPARK_N = 80;

export const useTelemetry = defineStore("telemetry", () => {
  const state = ref<PawnState>("IDLE");
  const meter = shallowRef<MeterMessage | null>(null);
  const status = shallowRef<Partial<StatusMessage>>({});
  const wakeModel = ref("—");
  const spark: number[] = [];
  const sparkRev = ref(0);
  const beepSeq = ref(0);
  const bargeSeq = ref(0);
  const faultSeq = ref(0);
  const lastUtterance = ref<{ duration_ms: number; infer_ms: number; rtf: number } | null>(null);
  const lastIntent = ref<{ intent: string; source: string; parse_ms: number } | null>(null);
  const ttsMs = ref<number | null>(null);

  const wakeThreshold = computed(() => Number(status.value.wake_threshold ?? 0.5));
  const awake = computed(() => state.value !== "IDLE");

  function setState(next: string) {
    if (next && next !== state.value) state.value = next as PawnState;
  }

  function applyMeter(m: MeterMessage) {
    meter.value = m;
    setState(m.state);
    spark.push(m.wake_score);
    if (spark.length > SPARK_N) spark.splice(0, spark.length - SPARK_N);
    sparkRev.value++;
  }

  function applyStatus(s: Partial<StatusMessage>) {
    status.value = { ...status.value, ...s };
  }

  return {
    state,
    meter,
    status,
    wakeModel,
    spark,
    sparkRev,
    beepSeq,
    bargeSeq,
    faultSeq,
    lastUtterance,
    lastIntent,
    ttsMs,
    wakeThreshold,
    awake,
    setState,
    applyMeter,
    applyStatus,
  };
});
