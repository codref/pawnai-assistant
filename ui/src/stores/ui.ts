// HUD layout toggles shared by the mast buttons and keyboard shortcuts.
import { defineStore } from "pinia";
import { storedRef } from "@/lib/prefs";
import { useWindows } from "./windows";

const MODULES = "sys:modules";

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

  return { telemetry, toggleTelemetry, toggleModules };
});
