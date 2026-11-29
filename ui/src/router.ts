import { createRouter, createWebHistory } from "vue-router";
import HudView from "./pages/HudView.vue";

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/", name: "hud", component: HudView },
    { path: "/pill", name: "pill", component: () => import("./pages/PillView.vue") },
    { path: "/settings/:tab?", name: "settings", component: () => import("./pages/SettingsPage.vue") },
    { path: "/:rest(.*)*", redirect: "/" },
  ],
});
