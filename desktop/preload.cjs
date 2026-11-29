// window.pawnDesktop: the only bridge between the HUD page and the shell (see ui/src/lib/desktop.ts).
const { contextBridge, ipcRenderer } = require("electron");

const version = (process.argv.find((a) => a.startsWith("--pawn-version=")) || "").split("=")[1] || "";

contextBridge.exposeInMainWorld("pawnDesktop", {
  version,
  getSettings: () => ipcRenderer.invoke("pawn:get-settings"),
  setSettings: (patch) => ipcRenderer.invoke("pawn:set-settings", patch),
  serviceStatus: () => ipcRenderer.invoke("pawn:service-status"),
  serviceAction: (name, action) => ipcRenderer.invoke("pawn:service-action", name, action),
  notify: (title, body) => ipcRenderer.send("pawn:notify", title, body),
  setPill: (on) => ipcRenderer.send("pawn:set-pill", !!on),
  hide: () => ipcRenderer.send("pawn:hide"),
});
