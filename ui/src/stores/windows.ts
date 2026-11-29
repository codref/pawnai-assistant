// HUD window manager state (port of the old wm.js): chamfered windows over the stage,
// anchors with cascade + no-overlap placement, minimize-to-tray, modal, per-kind
// remembered rects. Components render it (components/wm); widgets and system panels
// open windows through this store.
import { defineStore } from "pinia";
import { reactive, ref } from "vue";

export type Anchor = "tl" | "tr" | "bl" | "br" | "center";
export type CloseReason = "user" | "server" | "replace" | "program";
export type WinContent = { type: "widget"; widgetId: string } | { type: "panel"; panel: string };

export interface Win {
  uid: number;
  id: string;
  kind: string;
  title: string;
  sub: string;
  idx: string;
  anchor: Anchor;
  modal: boolean;
  closable: boolean;
  minimizable: boolean;
  resizable: boolean;
  content: WinContent;
  minimized: boolean;
  closing: boolean;
  pinned: boolean;
  resized: boolean;
  placed: boolean;
  z: number;
  x: number;
  y: number;
  w: number;
  h: number | null;
  flashSeq: number;
  alert: boolean;
}

export interface OpenOptions {
  id: string;
  kind?: string;
  title?: string;
  anchor?: Anchor;
  modal?: boolean;
  closable?: boolean;
  minimizable?: boolean;
  resizable?: boolean;
  w?: number;
  h?: number;
  content: WinContent;
}

const STORE = "pawn.wm.";
const GAP = 14;
const CASCADE = 26;
const TRAY_H = 40;

interface Rect {
  x?: number;
  y?: number;
  w?: number;
  h?: number;
}

function load(kind: string): Rect | null {
  try {
    const raw = localStorage.getItem(STORE + kind);
    return raw ? (JSON.parse(raw) as Rect) : null;
  } catch {
    return null;
  }
}

function save(kind: string, rect: Rect): void {
  try {
    localStorage.setItem(STORE + kind, JSON.stringify(rect));
  } catch {
    /* private mode etc. */
  }
}

const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v));

export const useWindows = defineStore("windows", () => {
  const wins = ref<Win[]>([]);
  const layer = reactive({ w: 800, h: 600 });
  const sizes = new Map<string, { w: number; h: number }>(); // measured, not reactive
  const closeHandlers = new Map<string, ((reason: CloseReason) => void)[]>();
  let z = 10;
  let serial = 0;

  const get = (id: string) => wins.value.find((w) => w.id === id) ?? null;
  const visible = () => wins.value.filter((w) => !w.minimized && !w.closing);

  function sizeOf(w: Win) {
    return sizes.get(w.id) ?? { w: w.w, h: w.h ?? 160 };
  }

  function placeAt(win: Win, width: number, height: number): { x: number; y: number } {
    const others = visible().filter((w) => w !== win && w.placed);
    const off = others.filter((w) => w.anchor === win.anchor).length * CASCADE;
    let x: number;
    let y: number;
    switch (win.anchor) {
      case "tl":
        x = GAP + off;
        y = GAP + off;
        break;
      case "bl":
        x = GAP + off;
        y = layer.h - height - GAP - TRAY_H - off;
        break;
      case "br":
        x = layer.w - width - GAP - off;
        y = layer.h - height - GAP - TRAY_H - off;
        break;
      case "center":
        x = (layer.w - width) / 2 + off;
        y = Math.max(GAP, (layer.h - height) / 2.6) + off;
        break;
      default:
        x = layer.w - width - GAP - off;
        y = GAP + off;
    }
    x = clamp(x, 0, Math.max(0, layer.w - width));
    y = clamp(y, 0, Math.max(0, layer.h - height));
    // Don't land on another window: slide away from the anchor edge.
    const down = win.anchor !== "bl" && win.anchor !== "br";
    for (let i = 0; i < 12; i++) {
      const hit = others.find((o) => {
        const s = sizeOf(o);
        return x < o.x + s.w && x + width > o.x && y < o.y + s.h && y + height > o.y;
      });
      if (!hit) break;
      const hs = sizeOf(hit);
      const ny = down ? hit.y + hs.h + GAP / 2 : hit.y - height - GAP / 2;
      if (ny < 0 || ny + height > layer.h) break; // no room: overlap, focus decides
      y = ny;
    }
    return { x, y };
  }

  function focus(id: string) {
    const win = get(id);
    if (!win || win.closing) return;
    if (win.minimized) win.minimized = false;
    if (win.z < z) win.z = ++z;
  }

  function open(opts: OpenOptions): Win {
    const existing = get(opts.id);
    if (existing && !existing.closing) {
      if (opts.title) existing.title = opts.title;
      focus(existing.id);
      return existing;
    }
    if (existing) wins.value = wins.value.filter((w) => w !== existing);
    const kind = opts.kind || opts.id;
    const modal = !!opts.modal;
    const remembered = modal ? null : load(kind);
    serial++;
    const win: Win = {
      uid: serial,
      id: opts.id,
      kind,
      title: opts.title || kind.toUpperCase(),
      sub: "",
      idx: String(serial % 100).padStart(2, "0"),
      anchor: opts.anchor || "tr",
      modal,
      closable: opts.closable !== false,
      minimizable: opts.minimizable !== false && !modal,
      resizable: opts.resizable !== false,
      content: opts.content,
      minimized: false,
      closing: false,
      pinned: !!(remembered && remembered.x != null),
      resized: !!remembered?.h,
      placed: false,
      z: ++z,
      x: remembered?.x ?? 0,
      y: remembered?.y ?? 0,
      w: remembered?.w || opts.w || 300,
      h: remembered?.h || opts.h || null,
      flashSeq: 0,
      alert: false,
    };
    wins.value.push(win);
    return wins.value[wins.value.length - 1];
  }

  /** Called by the window component once its content is mounted (real size known). */
  function settle(id: string, size: { w: number; h: number }) {
    const win = get(id);
    if (!win || win.closing) return;
    sizes.set(id, size);
    if (win.pinned) {
      win.x = clamp(win.x, 0, Math.max(0, layer.w - size.w));
      win.y = clamp(win.y, 0, Math.max(0, layer.h - size.h));
    } else {
      Object.assign(win, placeAt(win, size.w, size.h));
    }
    win.placed = true;
  }

  /** Size changed (content loaded, data grew): keep the window inside the stage. */
  function measured(id: string, size: { w: number; h: number }, replace = false) {
    sizes.set(id, size);
    const win = get(id);
    if (!win || win.closing) return;
    if (replace && !win.pinned) {
      Object.assign(win, placeAt(win, size.w, size.h));
      return;
    }
    win.x = clamp(win.x, 0, Math.max(0, layer.w - size.w));
    win.y = clamp(win.y, 0, Math.max(0, layer.h - size.h));
  }

  function moveTo(id: string, x: number, y: number) {
    const win = get(id);
    if (!win) return;
    const s = sizeOf(win);
    win.x = clamp(x, 0, Math.max(0, layer.w - s.w));
    win.y = clamp(y, 0, Math.max(0, layer.h - s.h));
  }

  function resizeTo(id: string, w: number, h: number) {
    const win = get(id);
    if (!win) return;
    win.resized = true;
    win.w = clamp(w, 220, layer.w - win.x);
    win.h = clamp(h, 96, layer.h - win.y);
  }

  /** End of a drag or resize: the user placed it, remember it for this kind. */
  function pin(id: string) {
    const win = get(id);
    if (!win) return;
    win.pinned = true;
    if (!win.modal) save(win.kind, { x: win.x, y: win.y, w: win.resized ? win.w : undefined, h: win.resized ? win.h ?? undefined : undefined });
  }

  function minimize(id: string) {
    const win = get(id);
    if (!win || !win.minimizable || win.minimized) return;
    win.minimized = true;
    const next = topmost();
    if (next) focus(next.id);
  }

  function restore(id: string) {
    const win = get(id);
    if (!win) return;
    win.minimized = false;
    win.alert = false;
    focus(id);
  }

  function flash(id: string) {
    const win = get(id);
    if (!win) return;
    win.flashSeq++;
    if (win.minimized) win.alert = true;
  }

  function setSub(id: string, text: string) {
    const win = get(id);
    if (win && win.sub !== text) win.sub = text;
  }

  function setTitle(id: string, text: string) {
    const win = get(id);
    if (win && text) win.title = text;
  }

  function onClose(id: string, fn: (reason: CloseReason) => void) {
    const list = closeHandlers.get(id) ?? [];
    list.push(fn);
    closeHandlers.set(id, list);
  }

  function close(id: string, reason: CloseReason = "program") {
    const win = get(id);
    if (!win || win.closing) return;
    win.closing = true;
    const handlers = closeHandlers.get(id) ?? [];
    closeHandlers.delete(id);
    for (const fn of handlers) {
      try {
        fn(reason);
      } catch (e) {
        console.error(e);
      }
    }
    const next = topmost();
    if (next) focus(next.id);
  }

  /** The close animation finished: drop it. */
  function remove(id: string) {
    wins.value = wins.value.filter((w) => !(w.id === id && w.closing));
    if (!get(id)) sizes.delete(id);
  }

  function topmost(): Win | null {
    let best: Win | null = null;
    for (const w of visible()) if (!best || w.z > best.z) best = w;
    return best;
  }

  function closeTopmost(): boolean {
    const w = topmost();
    if (w?.closable) {
      close(w.id, "user");
      return true;
    }
    return false;
  }

  return {
    wins,
    layer,
    get,
    open,
    settle,
    measured,
    moveTo,
    resizeTo,
    pin,
    focus,
    minimize,
    restore,
    flash,
    setSub,
    setTitle,
    onClose,
    close,
    remove,
    topmost,
    closeTopmost,
  };
});
