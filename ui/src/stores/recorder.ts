// Live recorder state relayed by the assistant ({"type":"recorder"} messages):
// drives the REC chip, the orb's recording ring, the session window and log lines.
import { defineStore } from "pinia";
import { computed, markRaw, ref, shallowRef } from "vue";
import type { AmbientCandidate } from "@/api/settings";

export interface RecChunk {
  index: number;
  status: string; // saving | uploaded | diarize_published | saved | upload_failed
}

export interface RecStatus {
  reachable: boolean;
  recording: boolean;
  disabled?: boolean;
  session_id?: string;
  session_label?: string;
  device_name?: string;
  elapsed_sec?: number;
  chunk_size_sec?: number;
  chunk_elapsed_sec?: number;
  chunks?: RecChunk[];
  pending_uploads?: number;
  notes?: number;
  screenshots_enabled?: boolean;
  last_error?: string | null;
  received_at_ms?: number;
  /** Always-on listening (null = not configured). */
  ambient?: AmbientStatus | null;
}

export interface AmbientStatus {
  enabled: boolean;
  source?: string; // PulseAudio source ambient listens on
  meter?: boolean; // the recorder streams ambient_level (input waveform) while on
  paused?: string | null; // "manual" | "assistant"
  error?: string | null;
  checker: boolean;
  current: AmbientCandidate | null;
  kept: AmbientCandidate[];
}

/** Waveform envelope kept for the HUD: linear 0..1 peaks, PEAKS_PER_SEC of them per second. */
export const PEAKS_PER_SEC = 20;
export const PEAK_HISTORY = 12 * PEAKS_PER_SEC;

export const useRecorder = defineStore("recorder", () => {
  const status = shallowRef<RecStatus>({ reachable: false, recording: false, disabled: true });
  const receivedAt = ref(Date.now());
  const levelDb = ref(-90);
  const shotSeq = ref(0);
  const failSeq = ref(0);
  const stopSeq = ref(0);
  const busy = ref(false);
  // Not reactive on purpose: canvases read it per frame; peakTotal bumps on every push.
  const peaks: number[] = markRaw([]);
  const peakTotal = ref(0);
  // Same envelope for the ambient listener's input (only streamed while its meter is on).
  const ambPeaks: number[] = markRaw([]);
  const ambPeakTotal = ref(0);
  const ambLevelDb = ref(-90);

  const recording = computed(() => status.value.recording);
  const online = computed(() => status.value.reachable);
  const ambient = computed(() => status.value.ambient ?? null);

  function setStatus(s: RecStatus) {
    if (s.recording && !status.value.recording) peaks.length = 0; // new take: fresh trace
    status.value = s;
    receivedAt.value = Date.now();
    if (!s.recording) levelDb.value = -90; // the last trace stays, frozen
  }

  function pushLevel(db: number, add: number[] = []) {
    levelDb.value = Number.isFinite(db) ? db : -90;
    if (!add.length) return;
    peaks.push(...add);
    if (peaks.length > PEAK_HISTORY) peaks.splice(0, peaks.length - PEAK_HISTORY);
    peakTotal.value += add.length;
  }

  function pushAmbientLevel(db: number, add: number[] = []) {
    ambLevelDb.value = Number.isFinite(db) ? db : -90;
    if (!add.length) return;
    ambPeaks.push(...add);
    if (ambPeaks.length > PEAK_HISTORY) ambPeaks.splice(0, ambPeaks.length - PEAK_HISTORY);
    ambPeakTotal.value += add.length;
  }

  /** Elapsed seconds at `now` (advanced from the last status, no drift between pushes). */
  function elapsedAt(now: number) {
    const s = status.value;
    const base = s.elapsed_sec ?? 0;
    return s.recording ? base + Math.max(0, (now - receivedAt.value) / 1000) : base;
  }

  function chunkProgressAt(now: number) {
    const s = status.value;
    if (!s.recording) return 0;
    const size = s.chunk_size_sec || 120;
    const el = (s.chunk_elapsed_sec ?? 0) + Math.max(0, (now - receivedAt.value) / 1000);
    return Math.max(0, Math.min(1, el / size));
  }

  return {
    status,
    receivedAt,
    levelDb,
    peaks,
    peakTotal,
    ambPeaks,
    ambPeakTotal,
    ambLevelDb,
    shotSeq,
    failSeq,
    stopSeq,
    busy,
    recording,
    online,
    ambient,
    setStatus,
    pushLevel,
    pushAmbientLevel,
    elapsedAt,
    chunkProgressAt,
  };
});

export function fmtClock(sec: number): string {
  const s = Math.max(0, Math.floor(sec));
  const hh = String(Math.floor(s / 3600)).padStart(2, "0");
  const mm = String(Math.floor((s % 3600) / 60)).padStart(2, "0");
  const ss = String(s % 60).padStart(2, "0");
  return `${hh}:${mm}:${ss}`;
}
