// HUD keys: M modules, D telemetry, Esc stops PAWN talking (else closes the top
// window); main.ts adds the rest (R record, N note, B mark, I insights…). Letters are ignored while typing.
import { useListen } from "@/stores/listen";
import { useHudUi } from "@/stores/ui";
import { useWindows } from "@/stores/windows";

type Extra = Record<string, () => void>;
const extra: Extra = {};

export function addShortcut(key: string, fn: () => void): void {
  extra[key.toLowerCase()] = fn;
}

export function installShortcuts(): void {
  const ui = useHudUi();
  const wm = useWindows();
  const listen = useListen();
  document.addEventListener("keydown", (ev) => {
    if (location.pathname !== "/") return; // the settings page has its own keys
    if (ev.key === "Escape") {
      if (listen.stopSpeaking() || wm.closeTopmost()) ev.preventDefault();
      return;
    }
    if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
    const t = ev.target as HTMLElement | null;
    if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
    const k = ev.key.toLowerCase();
    if (k === "m") ui.toggleModules();
    else if (k === "d") ui.toggleTelemetry();
    else if (extra[k]) extra[k]();
    else return;
    ev.preventDefault();
  });
}
