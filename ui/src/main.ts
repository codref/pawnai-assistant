import { createApp } from "vue";
import { createPinia } from "pinia";
import { Dialog, Notify, Quasar } from "quasar";
import "@quasar/extras/material-icons/material-icons.css";
import "quasar/src/css/index.sass";
import "@fontsource/orbitron/700.css";
import "@fontsource/share-tech-mono/400.css";
import "./styles/tokens.css";
import "./styles/hud.css";
import "./styles/wm.css";

import App from "./App.vue";
import { router } from "./router";
import { socket } from "./api/socket";
import { installHud } from "./lib/hud";
import { addShortcut, installShortcuts } from "./lib/shortcuts";
import { installRecorderFeed } from "./lib/recorderFeed";
import { setTickerClock } from "./lib/ticker";
import { trackVisibility } from "./lib/visibility";
import { toggleWake } from "./lib/wake";
import { errorText } from "./api/http";
import { recorderApi } from "./api/settings";
import { useAudioRoute } from "./stores/audioRoute";
import { useLog } from "./stores/log";
import { useRecorder } from "./stores/recorder";
import { useWidgets } from "./stores/widgets";

const app = createApp(App);
app.use(createPinia());
app.use(Quasar, {
  plugins: { Notify, Dialog },
  config: { dark: true, notify: { position: "bottom-left", timeout: 3500 } },
});
app.use(router);

trackVisibility();
installHud();
installRecorderFeed();
installShortcuts();
addShortcut("s", () => void router.push("/settings"));
addShortcut("p", () => void toggleWake());
// Recorder: R opens the start form or the take's controls (Stop is focused), N a note, B marks now.
addShortcut("r", () => useRecorder().openMenu("stop"));
addShortcut("n", () => useRecorder().recording && useRecorder().openMenu("note"));
addShortcut("b", () => {
  if (useRecorder().recording) recorderApi.act("mark").catch((e) => useLog().push("fault", `recorder: ${errorText(e)}`, [], "⚠"));
});
// Live insights: show or hide the window (it only has content while recording).
addShortcut("i", () => useWidgets().action("insights:main", "toggle"));
addShortcut("o", () => void useAudioRoute().cycle());
const widgets = useWidgets();
setTickerClock(() => widgets.now());
socket.start();
app.mount("#app");
