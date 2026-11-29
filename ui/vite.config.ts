import { fileURLToPath, URL } from "node:url";
import { defineConfig, loadEnv } from "vite";
import vue from "@vitejs/plugin-vue";
import { quasar, transformAssetUrls } from "@quasar/vite-plugin";

// `pawn-assistant serve` serves the build at / (pawn_assistant/static/dist).
// Dev: `npm run dev` on :5173, proxying the API and the socket to PAWN_URL.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const target = env.PAWN_URL || "http://127.0.0.1:8787";
  // The server only accepts its own origin (see server/origin.py): present as it.
  const asTarget = {
    target,
    changeOrigin: true,
    configure: (proxy: any) => {
      proxy.on("proxyReq", (req: any) => req.setHeader("origin", target));
      proxy.on("proxyReqWs", (req: any) => req.setHeader("origin", target));
    },
  };
  return {
    base: "/",
    plugins: [
      vue({ template: { transformAssetUrls } }),
      quasar({ sassVariables: fileURLToPath(new URL("./src/styles/quasar-variables.sass", import.meta.url)) }),
    ],
    resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
    build: {
      target: "es2022",
      outDir: fileURLToPath(new URL("../pawn_assistant/static/dist", import.meta.url)),
      emptyOutDir: true,
      chunkSizeWarningLimit: 1200,
    },
    server: {
      port: 5173,
      proxy: {
        "/ws": { ...asTarget, ws: true },
        "/api": asTarget,
        "/plugins": asTarget,
        "/health": asTarget,
      },
    },
  };
});
