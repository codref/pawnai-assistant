// Mute / listen (the P key, the telemetry button). Over the socket when it is up
// (listen mode, see stores/listen.ts); POST /api/system/wake otherwise.
import { api } from "@/api/http";
import { useListen } from "@/stores/listen";

export async function toggleWake(paused?: boolean): Promise<void> {
  const listen = useListen();
  if (paused === undefined ? listen.toggle() : listen.set(paused)) return;
  await api("POST", "/api/system/wake", paused === undefined ? {} : { paused });
}
