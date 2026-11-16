import { readFileSync } from "node:fs";
import type { IncomingMessage, ServerResponse } from "node:http";
import { fileURLToPath } from "node:url";
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";

// The UI calls /api/*; Vite forwards it to the itops backend, so the backend needs no CORS setup.
// Use 127.0.0.1 rather than localhost: uvicorn listens on IPv4 only.
const backend = process.env.ITOPS_API_URL ?? "http://127.0.0.1:8080";

const proxy = {
  "/api": {
    target: backend,
    changeOrigin: true,
    rewrite: (path: string) => path.replace(/^\/api/, ""),
    timeout: 300_000,
    proxyTimeout: 300_000,
  },
};

// Dev and `vite preview` only: serve ui/config.dev.json at /config.json (AD-12). config.json is never part of
// the build; the hosting layer supplies it per environment.
function devConfig(): Plugin {
  const file = fileURLToPath(new URL("./config.dev.json", import.meta.url));
  const serveConfig = (_req: IncomingMessage, res: ServerResponse) => {
    res.setHeader("Content-Type", "application/json");
    res.setHeader("Cache-Control", "no-store");
    res.end(readFileSync(file, "utf-8"));
  };
  return {
    name: "itops-dev-config",
    configureServer(server) {
      server.middlewares.use("/config.json", serveConfig);
    },
    configurePreviewServer(server) {
      server.middlewares.use("/config.json", serveConfig);
    },
  };
}

export default defineConfig({
  plugins: [react(), devConfig()],
  server: { port: 5173, proxy },
  preview: { port: 4173, proxy },
  build: {
    rollupOptions: {
      input: {
        main: fileURLToPath(new URL("./index.html", import.meta.url)),
        redirect: fileURLToPath(new URL("./redirect.html", import.meta.url)),
      },
    },
  },
});
