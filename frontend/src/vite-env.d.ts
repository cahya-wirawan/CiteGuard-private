/// <reference types="vite/client" />

/** The project version, injected at build time from the VERSION file. */
declare const __APP_VERSION__: string;

/** The summaries of benchmarks/results/*.json, read at build time (vite/benchmarkResults.ts). */
declare module "virtual:benchmark-results" {
  const results: import("@/benchmarks/summaries").ResultSummary[];
  export default results;
}
