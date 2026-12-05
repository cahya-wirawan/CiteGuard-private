/// <reference types="vitest/config" />
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

import { benchmarkResults } from "./vite/benchmarkResults";

// The single source of the version is the VERSION file at the repository root.
function appVersion(): string {
  const file = fileURLToPath(new URL("../VERSION", import.meta.url));
  return readFileSync(file, "utf8").trim();
}

export default defineConfig({
  // The benchmark dashboard reads the committed results files at build time (W4-07).
  plugins: [
    react(),
    tailwindcss(),
    benchmarkResults(fileURLToPath(new URL("../benchmarks/results", import.meta.url))),
  ],
  resolve: {
    alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) },
  },
  define: {
    __APP_VERSION__: JSON.stringify(appVersion()),
  },
  // The browser talks to the API on the same origin, so the session cookies are
  // first-party: /api goes to the API started with `uv run uvicorn app.main:app`.
  // In the container image nginx does the same (frontend/nginx.conf).
  server: {
    proxy: {
      "/api": process.env.API_PROXY_TARGET ?? "http://127.0.0.1:8000",
    },
  },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{ts,tsx}"],
    setupFiles: ["src/test/setup.ts"],
  },
});
