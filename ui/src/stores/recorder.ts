// Live recorder state relayed by the assistant ({"type":"recorder"} messages):
// drives the REC chip, the orb's recording ring, the session window and log lines.
import { defineStore } from "pinia";
import { computed, ref, shallowRef } from "vue";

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
}

export const useRecorder = defineStore("recorder", () => {
  const status = shallowRef<RecStatus>({ reachable: false, recording: false, disabled: true });
  const receivedAt = ref(Date.now());
  const levelDb = ref(-90);
  const shotSeq = ref(0);
  const failSeq = ref(0);
  const stopSeq = ref(0);
  const busy = ref(false);

  const recording = computed(() => status.value.recording);
  const online = computed(() => status.value.reachable);

  function setStatus(s: RecStatus) {
    status.value = s;
    receivedAt.value = Date.now();
    if (!s.recording) levelDb.value = -90;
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

  return { status, receivedAt, levelDb, shotSeq, failSeq, stopSeq, busy, recording, online, setStatus, elapsedAt, chunkProgressAt };
});

export function fmtClock(sec: number): string {
  const s = Math.max(0, Math.floor(sec));
  const hh = String(Math.floor(s / 3600)).padStart(2, "0");
  const mm = String(Math.floor((s % 3600) / 60)).padStart(2, "0");
  const ss = String(s % 60).padStart(2, "0");
  return `${hh}:${mm}:${ss}`;
}
