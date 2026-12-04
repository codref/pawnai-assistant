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
import { useAudioRoute } from "./stores/audioRoute";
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
addShortcut("o", () => void useAudioRoute().cycle());
const widgets = useWidgets();
setTickerClock(() => widgets.now());
socket.start();
app.mount("#app");
