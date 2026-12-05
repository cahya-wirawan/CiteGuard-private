/* The benchmark dashboard's data (W4-07): the virtual module
   `virtual:benchmark-results` is the summaries of benchmarks/results/*.json,
   read when the app is built (or served by the dev server). Only the summaries
   reach the bundle, never the per-claim predictions or runs, and a new results
   file shows after the next build. */

import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

import type { Plugin } from "vite";

import { summarise, type ResultSummary } from "../src/benchmarks/summaries";

const ID = "virtual:benchmark-results";
const RESOLVED = `\0${ID}`;

export function resultFiles(directory: string): string[] {
  try {
    return readdirSync(directory)
      .filter((name) => name.endsWith(".json"))
      .sort();
  } catch {
    return []; // no results directory, as in an image built without it
  }
}

export function readResults(directory: string): ResultSummary[] {
  return resultFiles(directory).map((name) => {
    try {
      return summarise(name, JSON.parse(readFileSync(join(directory, name), "utf8")));
    } catch {
      return summarise(name, null);
    }
  });
}

export function benchmarkResults(directory: string): Plugin {
  return {
    name: "citeguard-benchmark-results",
    resolveId: (id) => (id === ID ? RESOLVED : undefined),
    load(id) {
      if (id !== RESOLVED) return undefined;
      // A changed file reloads the module in the dev server; a new file needs a restart.
      for (const name of resultFiles(directory)) this.addWatchFile(join(directory, name));
      return `export default ${JSON.stringify(readResults(directory))};`;
    },
  };
}
