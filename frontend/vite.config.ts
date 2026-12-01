import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import { readFileSync } from "node:fs";

const version = readFileSync(new URL("../VERSION", import.meta.url), "utf-8").trim();
// `npm run dev` proxies the API to a running `bcd-control serve` (BCD_SIMULATE=1 works).
const target = process.env.BCD_DEV_SERVER ?? "http://127.0.0.1:8080";

export default defineConfig({
  plugins: [react()],
  define: { __APP_VERSION__: JSON.stringify(version) },
  build: {
    // Served by the Python package (see bcdcontrol/web/server.py).
    outDir: "../bcdcontrol/static",
    emptyOutDir: true,
  },
  server: {
    proxy: {
      "/api": { target, ws: true, changeOrigin: true },
    },
  },
});
