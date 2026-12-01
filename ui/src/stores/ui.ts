// HUD layout toggles shared by the mast buttons and keyboard shortcuts.
import { defineStore } from "pinia";
import { storedRef } from "@/lib/prefs";
import { useWindows } from "./windows";

const MODULES = "sys:modules";
export const AMBIENT = "sys:ambient";

export const useHudUi = defineStore("hudUi", () => {
  const telemetry = storedRef("pawn.hud.telemetry", false);

  function toggleTelemetry() {
    telemetry.value = !telemetry.value;
  }

  function toggleModules() {
    const wm = useWindows();
    const win = wm.get(MODULES);
    if (win && !win.closing) wm.close(MODULES, "user");
    else
      wm.open({
        id: MODULES,
        kind: "modules",
        title: "MODULES",
        anchor: "center",
        modal: true,
        w: 560,
        content: { type: "panel", panel: "modules" },
      });
  }

  /** The ambient recording window (live capture, keep / cut & send / source). Opens or focuses. */
  function openAmbient() {
    useWindows().open({
      id: AMBIENT,
      kind: "ambient",
      title: "AMBIENT",
      anchor: "bl",
      w: 340,
      content: { type: "panel", panel: "ambient" },
    });
  }

  function toggleAmbient() {
    const wm = useWindows();
    const win = wm.get(AMBIENT);
    if (win && !win.closing && !win.minimized) wm.close(AMBIENT, "user");
    else openAmbient();
  }

  return { telemetry, toggleTelemetry, toggleModules, openAmbient, toggleAmbient };
});
