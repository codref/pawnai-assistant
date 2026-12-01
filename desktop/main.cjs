// PAWN desktop shell. Thin by design: the HUD is served by `pawn-assistant serve`
// and loaded from it (so UI and backend always match). This process owns the tray,
// hotkeys, notifications, the window lifecycle and the systemd --user services.
//
// Memory: closing the window destroys it (renderer freed); the tray stays.
const path = require("node:path");
const { app, BrowserWindow, Tray, Menu, nativeImage, ipcMain, globalShortcut, Notification, shell, dialog } = require("electron");
const settingsStore = require("./lib/settings.cjs");
const services = require("./lib/services.cjs");
const autostart = require("./lib/autostart.cjs");
const { trayView, notifications } = require("./lib/state.cjs");

const VERSION = require("./package.json").version;
const ASSETS = path.join(__dirname, "assets");
const POLL_MS = 1500;
const FLAGS = new Set(["--toggle-recording", "--toggle-hud", "--pause-wake", "--pill", "--minimized"]);

let settings;
let tray = null;
let mainWin = null;
let pillWin = null;
let quitting = false;
let last = null; // { health, recorder }
let lastView = null;
let hotkeyErrors = [];

// ---------------------------------------------------------------- helpers

const hudOrigin = () => new URL(settings.hudUrl).origin;
const hud = (p = "/") => new URL(p, settings.hudUrl).toString();

async function getJson(p, timeout = 1200) {
  try {
    const res = await fetch(hud(p), { signal: AbortSignal.timeout(timeout) });
    return res.ok ? await res.json() : null;
  } catch {
    return null;
  }
}

async function post(p, body = {}) {
  const res = await fetch(hud(p), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(130000),
  });
  if (!res.ok) throw new Error(`${p}: ${res.status} ${await res.text()}`);
  return res.json();
}

function notify(title, body) {
  if (!settings.notifications || !Notification.isSupported()) return;
  new Notification({ title, body, icon: path.join(ASSETS, "icon-64.png"), silent: false }).show();
}

function trustedSender(event) {
  const url = event.senderFrame?.url || "";
  return url.startsWith(hudOrigin()) || url.startsWith("file://");
}

// ---------------------------------------------------------------- windows

function webPreferences() {
  return {
    preload: path.join(__dirname, "preload.cjs"),
    contextIsolation: true,
    sandbox: true,
    nodeIntegration: false,
    backgroundThrottling: true,
    spellcheck: false,
    additionalArguments: [`--pawn-version=${VERSION}`],
  };
}

function lockNavigation(win) {
  win.webContents.on("will-navigate", (e, url) => {
    if (!url.startsWith(hudOrigin()) && !url.startsWith("file://")) e.preventDefault();
  });
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:/.test(url)) void shell.openExternal(url);
    return { action: "deny" };
  });
}

async function loadHud(win, route = "/") {
  if (last?.health || (await getJson("/health"))) await win.loadURL(hud(route));
  else await win.loadFile(path.join(__dirname, "offline.html"), { query: { hud: settings.hudUrl, route } });
}

function showMain(route = "/") {
  if (pillWin) {
    pillWin.destroy();
    pillWin = null;
  }
  if (mainWin) {
    if (mainWin.isMinimized()) mainWin.restore();
    mainWin.show();
    mainWin.focus();
    return mainWin;
  }
  mainWin = new BrowserWindow({
    width: 1280,
    height: 820,
    minWidth: 720,
    minHeight: 480,
    show: false,
    title: "PAWN",
    backgroundColor: "#05080c",
    autoHideMenuBar: true,
    icon: path.join(ASSETS, "icon-256.png"),
    webPreferences: webPreferences(),
  });
  lockNavigation(mainWin);
  mainWin.once("ready-to-show", () => mainWin?.show());
  mainWin.on("closed", () => {
    mainWin = null;
  });
  void loadHud(mainWin, route);
  return mainWin;
}

function showPill() {
  if (mainWin) {
    mainWin.destroy();
    mainWin = null;
  }
  if (pillWin) {
    pillWin.show();
    return pillWin;
  }
  const b = settings.pillBounds || {};
  pillWin = new BrowserWindow({
    width: 300,
    height: 100,
    x: b.x,
    y: b.y,
    frame: false,
    resizable: false,
    alwaysOnTop: true,
    skipTaskbar: true,
    show: false,
    backgroundColor: "#05080c",
    webPreferences: webPreferences(),
  });
  lockNavigation(pillWin);
  pillWin.once("ready-to-show", () => pillWin?.showInactive());
  pillWin.on("moved", () => {
    if (!pillWin) return;
    const { x, y } = pillWin.getBounds();
    settings = { ...settings, pillBounds: { x, y } };
    settingsStore.save(app.getPath("userData"), settings);
  });
  pillWin.on("closed", () => {
    pillWin = null;
  });
  void loadHud(pillWin, "/pill");
  return pillWin;
}

function toggleHud() {
  if (mainWin?.isVisible() && mainWin.isFocused()) mainWin.destroy();
  else showMain();
}

function hideAll() {
  mainWin?.destroy();
  pillWin?.destroy();
}

// ---------------------------------------------------------------- actions

async function toggleRecording() {
  try {
    await post(last?.recorder?.recording ? "/api/recorder/stop" : "/api/recorder/start");
  } catch (e) {
    notify("Recorder", String(e.message || e));
  }
}

async function toggleWake() {
  try {
    await post("/api/system/wake", {});
  } catch (e) {
    notify("PAWN", String(e.message || e));
  }
}

async function toggleAmbient(on) {
  try {
    await post(`/api/recorder/ambient/${on ? "enable" : "disable"}`);
  } catch (e) {
    notify("Ambient recording", String(e.message || e));
  }
}

async function recorderAction(action) {
  try {
    await post(`/api/recorder/${action}`);
  } catch (e) {
    notify("Recorder", String(e.message || e));
  }
}

async function serviceAction(name, action) {
  try {
    return await services.act(settings.units, name, action);
  } catch (e) {
    void dialog.showMessageBox({ type: "error", message: `${name}: ${e.message}` });
    return services.status(settings.units);
  }
}

function handleFlags(argv) {
  if (argv.includes("--toggle-recording")) return void toggleRecording();
  if (argv.includes("--pause-wake")) return void toggleWake();
  if (argv.includes("--pill")) return void showPill();
  if (argv.includes("--toggle-hud")) return void toggleHud();
  showMain();
}

// ---------------------------------------------------------------- tray

function buildMenu(view) {
  const rec = view.recording;
  return Menu.buildFromTemplate([
    { label: "Show HUD", click: () => showMain() },
    { label: "Pill (always on top)", type: "checkbox", checked: !!pillWin, click: (i) => (i.checked ? showPill() : showMain()) },
    { type: "separator" },
    { label: rec ? "■ Stop recording" : "● Start recording", enabled: !!last?.recorder?.reachable, click: toggleRecording },
    { label: "Flush chunk", enabled: rec, click: () => recorderAction("flush") },
    { label: "Screenshot", enabled: rec && !!last?.recorder?.screenshots_enabled, click: () => recorderAction("screenshot") },
    ...(last?.recorder?.ambient
      ? [{ label: "Ambient listening", type: "checkbox", checked: !!last.recorder.ambient.enabled, click: (i) => toggleAmbient(i.checked) }]
      : []),
    { type: "separator" },
    { label: view.paused ? "Resume wake word" : "Pause wake word", enabled: !!last?.health, click: toggleWake },
    { label: "Settings…", click: () => showMain("/settings") },
    {
      label: "Services",
      submenu: [
        { label: "Restart assistant", click: () => serviceAction("assistant", "restart") },
        { label: "Start assistant", click: () => services.ensureStarted(settings.units) },
      ],
    },
    { type: "separator" },
    { label: "Quit PAWN", click: () => ((quitting = true), app.quit()) },
  ]);
}

function applyView(view) {
  if (!tray) return;
  if (!lastView || lastView.icon !== view.icon) tray.setImage(nativeImage.createFromPath(path.join(ASSETS, `tray-${view.icon}.png`)));
  if (!lastView || lastView.tooltip !== view.tooltip) tray.setToolTip(view.tooltip);
  // The menu depends on more than the icon: rebuild only when one of these changes.
  const menuKey = JSON.stringify([view.recording, view.paused, view.state === "OFFLINE", !!last?.recorder?.reachable, !!last?.recorder?.screenshots_enabled, !!pillWin, last?.recorder?.ambient ? !!last.recorder.ambient.enabled : null]);
  if (!lastView || lastView.menuKey !== menuKey) tray.setContextMenu(buildMenu(view));
  lastView = { ...view, menuKey };
}

async function poll() {
  const health = await getJson("/health");
  const recorder = health ? await getJson("/api/recorder/status") : null;
  const cur = { health, recorder };
  const windowShown = !!(mainWin?.isVisible() && mainWin.isFocused());
  for (const n of notifications(last, cur)) if (!windowShown) notify(n.title, n.body);
  // Back online while showing the offline page: load the HUD.
  if (health && !last?.health) {
    for (const [win, route] of [[mainWin, "/"], [pillWin, "/pill"]]) {
      if (win && win.webContents.getURL().startsWith("file://")) void win.loadURL(hud(route));
    }
  }
  last = cur;
  applyView(trayView(health, recorder));
}

// ---------------------------------------------------------------- settings / hotkeys

function registerHotkeys() {
  globalShortcut.unregisterAll();
  hotkeyErrors = [];
  const map = { toggleHud, toggleRecording, pauseWake: toggleWake };
  for (const [name, fn] of Object.entries(map)) {
    const acc = settings.hotkeys[name];
    if (!acc) continue;
    try {
      if (!globalShortcut.register(acc, fn)) hotkeyErrors.push(`${name}: ${acc}`);
    } catch {
      hotkeyErrors.push(`${name}: ${acc} (invalid)`);
    }
  }
  if (hotkeyErrors.length) console.warn("global shortcuts not available:", hotkeyErrors.join(", "));
}

function execLine() {
  if (process.env.APPIMAGE) return `"${process.env.APPIMAGE}"`;
  return app.isPackaged ? `"${process.execPath}"` : `"${process.execPath}" "${app.getAppPath()}"`;
}

function applySettings(prev) {
  if (!prev || prev.autostart !== settings.autostart) autostart.set(settings.autostart, execLine());
  if (!prev || JSON.stringify(prev.hotkeys) !== JSON.stringify(settings.hotkeys)) registerHotkeys();
}

// ---------------------------------------------------------------- ipc (preload bridge)

function ipc() {
  ipcMain.handle("pawn:get-settings", (e) => (trustedSender(e) ? { ...settings, hotkeyErrors } : null));
  ipcMain.handle("pawn:set-settings", (e, patch) => {
    if (!trustedSender(e)) return null;
    const prev = settings;
    settings = settingsStore.merge(settings, patch);
    settingsStore.save(app.getPath("userData"), settings);
    applySettings(prev);
    return { ...settings, hotkeyErrors };
  });
  ipcMain.handle("pawn:service-status", (e) => (trustedSender(e) ? services.status(settings.units) : {}));
  ipcMain.handle("pawn:service-action", (e, name, action) => (trustedSender(e) ? serviceAction(name, action) : {}));
  ipcMain.on("pawn:notify", (e, title, body) => trustedSender(e) && notify(String(title), String(body)));
  ipcMain.on("pawn:set-pill", (e, on) => trustedSender(e) && (on ? showPill() : showMain()));
  ipcMain.on("pawn:hide", (e) => trustedSender(e) && BrowserWindow.fromWebContents(e.sender)?.destroy());
}

// ---------------------------------------------------------------- lifecycle

// Before `ready`: Chromium decides on the GPU process at startup.
if (!settingsStore.load(app.getPath("userData")).hardwareAcceleration) app.disableHardwareAcceleration();

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", (_e, argv) => handleFlags(argv));
  app.whenReady().then(async () => {
    settings = settingsStore.load(app.getPath("userData"));
    const urlFlag = process.argv.find((a) => a.startsWith("--hud-url="));
    if (urlFlag) settings = { ...settings, hudUrl: urlFlag.slice("--hud-url=".length) };
    ipc();
    applySettings(null);
    tray = new Tray(nativeImage.createFromPath(path.join(ASSETS, "tray-offline.png")));
    tray.setToolTip("PAWN");
    tray.on("click", toggleHud);
    applyView(trayView(null, null));
    if (settings.manageServices) await services.ensureStarted(settings.units);
    await poll();
    setInterval(poll, POLL_MS);
    const minimized = process.argv.includes("--minimized") || settings.startMinimized;
    if (process.argv.some((a) => FLAGS.has(a) && a !== "--minimized")) handleFlags(process.argv);
    else if (!minimized) settings.pillOnStart ? showPill() : showMain();
  });
  // Keep running in the tray when the last window closes (unless quitting).
  app.on("window-all-closed", () => {
    if (quitting || !settings?.closeToTray) app.quit();
  });
  app.on("before-quit", () => {
    quitting = true;
  });
  app.on("will-quit", () => globalShortcut.unregisterAll());
}
