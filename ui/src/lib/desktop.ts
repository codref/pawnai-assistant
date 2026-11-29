// The Electron shell's preload bridge (desktop/preload.cjs), absent in a browser.
export interface DesktopSettings {
  autostart: boolean;
  startMinimized: boolean;
  pillOnStart: boolean;
  closeToTray: boolean;
  notifications: boolean;
  manageServices: boolean;
  hardwareAcceleration: boolean;
  hotkeyErrors?: string[];
  hotkeys: { toggleHud: string; toggleRecording: string; pauseWake: string };
}

export interface DesktopBridge {
  version: string;
  getSettings(): Promise<DesktopSettings>;
  setSettings(patch: Partial<DesktopSettings>): Promise<DesktopSettings>;
  notify(title: string, body: string): void;
  setPill(on: boolean): void;
  hide(): void;
  serviceStatus(): Promise<Record<string, string>>;
  serviceAction(name: "assistant" | "recorder", action: "start" | "stop" | "restart"): Promise<Record<string, string>>;
  onState?(fn: (state: string) => void): void;
}

export function desktopBridge(): DesktopBridge | null {
  return (window as unknown as { pawnDesktop?: DesktopBridge }).pawnDesktop ?? null;
}
