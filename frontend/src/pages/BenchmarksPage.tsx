import results from "virtual:benchmark-results";

import { BenchmarkDashboard } from "@/benchmarks/BenchmarkDashboard";
import type { ResultSummary } from "@/benchmarks/summaries";
import { AppShell } from "@/components/AppShell";

/**
 * The benchmark and ablation dashboard (TDD §9.3, W4-07), from the results files
 * committed in benchmarks/results/ and read when the app was built.
 */
export function BenchmarksPage({ data = results }: { data?: readonly ResultSummary[] }) {
  return (
    <AppShell title="Benchmarks">
      <h1 className="font-serif text-3xl font-semibold tracking-tight">Benchmarks</h1>
      <p className="mt-2 max-w-2xl text-sm text-muted-foreground">
        The results of the evaluation runs: the ablations, the memory protocol and the injection
        suite, read from the {data.length} results {data.length === 1 ? "file" : "files"} in{" "}
        <code className="font-mono">benchmarks/results/</code> when this version of the app was built.
      </p>
      <div className="mt-8">
        <BenchmarkDashboard results={data} />
      </div>
    </AppShell>
  );
}

export default BenchmarksPage;
