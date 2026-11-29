// The one WebSocket to `pawn-assistant serve` (/ws): protocol 2, reconnect with backoff,
// meter subscription that follows whatever views currently need the fast meter.
import { ref } from "vue";
import type { MeterMode, ServerMessage } from "./protocol";

type Listener = (msg: ServerMessage) => void;

export class HudSocket {
  readonly connected = ref(false);
  private ws: WebSocket | null = null;
  private listeners = new Set<Listener>();
  private fastHolders = new Set<string>();
  private delay = 500;
  private closed = false;
  private timer: ReturnType<typeof setTimeout> | null = null;

  constructor(private readonly url: string) {}

  start(): void {
    this.closed = false;
    this.open();
  }

  stop(): void {
    this.closed = true;
    if (this.timer) clearTimeout(this.timer);
    this.ws?.close();
  }

  on(fn: Listener): () => void {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  send(msg: Record<string, unknown>): boolean {
    if (this.ws?.readyState !== WebSocket.OPEN) return false;
    this.ws.send(JSON.stringify(msg));
    return true;
  }

  /** A view that needs the full-rate meter (diagnostics) holds it while visible. */
  holdFastMeter(who: string, on: boolean): void {
    const before = this.mode();
    if (on) this.fastHolders.add(who);
    else this.fastHolders.delete(who);
    if (this.mode() !== before) this.subscribe();
  }

  private mode(): MeterMode {
    return this.fastHolders.size ? "fast" : "slow";
  }

  private subscribe(): void {
    this.send({ type: "subscribe", protocol: 2, meter: this.mode() });
  }

  private open(): void {
    const ws = new WebSocket(this.url);
    this.ws = ws;
    ws.onopen = () => {
      this.delay = 500;
      this.connected.value = true;
      this.subscribe();
    };
    ws.onmessage = (ev) => {
      let msg: ServerMessage;
      try {
        msg = JSON.parse(ev.data as string);
      } catch {
        return;
      }
      for (const fn of this.listeners) {
        try {
          fn(msg);
        } catch (e) {
          console.error("hud listener failed", e);
        }
      }
    };
    ws.onclose = () => {
      this.connected.value = false;
      if (this.ws === ws) this.ws = null;
      if (this.closed) return;
      this.timer = setTimeout(() => this.open(), this.delay);
      this.delay = Math.min(5000, this.delay * 1.5);
    };
    ws.onerror = () => ws.close();
  }
}

function defaultUrl(): string {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  return `${proto}://${location.host}/ws`;
}

export const socket = new HudSocket(defaultUrl());
