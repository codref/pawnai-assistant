// Pause / resume the wake word (POST /api/system/wake; the status message echoes it).
import { api } from "@/api/http";

export async function toggleWake(paused?: boolean): Promise<void> {
  await api("POST", "/api/system/wake", paused === undefined ? {} : { paused });
}
