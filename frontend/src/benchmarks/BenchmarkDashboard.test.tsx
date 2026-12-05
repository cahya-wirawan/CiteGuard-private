import { render, screen, within } from "@testing-library/react";
import { expect, test } from "vitest";

import { BenchmarkDashboard } from "@/benchmarks/BenchmarkDashboard";
import { summarise, type ResultSummary } from "@/benchmarks/summaries";
import full1 from "@/test/fixtures/ablation-results/2026-12-01-ablation-fictional-full-1.json";
import full2 from "@/test/fixtures/ablation-results/2026-12-02-ablation-fictional-full-2.json";
import denseOnly from "@/test/fixtures/ablation-results/2026-12-03-ablation-fictional-dense-only.json";

const ABLATIONS: ResultSummary[] = [
  summarise("2026-12-01-ablation-fictional-full-1.json", full1),
  summarise("2026-12-02-ablation-fictional-full-2.json", full2),
  summarise("2026-12-03-ablation-fictional-dense-only.json", denseOnly),
];

function row(table: HTMLElement, name: string): string[] {
  const header = within(table).getByRole("rowheader", { name });
  return within(header.closest("tr")!)
    .getAllByRole("cell")
    .map((cell) => cell.textContent ?? "");
}

test("the ablation table has one column per profile, with the spread of repeated runs", () => {
  render(<BenchmarkDashboard results={ABLATIONS} />);
  const table = screen.getByRole("table", { name: /Ablation results for fictional-suite/ });
  const headers = within(table).getAllByRole("columnheader").map((h) => h.textContent);
  expect(headers).toEqual(["Metric", "full2 runs", "dense-only1 run"]);
  const f1 = (full1.scores.accuracy.macro_f1 + full2.scores.accuracy.macro_f1) / 2;
  expect(row(table, "Macro-F1")).toEqual([
    `${f1.toFixed(3)}${full2.scores.accuracy.macro_f1.toFixed(3)}–${full1.scores.accuracy.macro_f1.toFixed(3)}`,
    denseOnly.scores.accuracy.macro_f1.toFixed(3),
  ]);
  // Recall@5 is undefined: the fixtures carry no retrieval checks.
  expect(row(table, "Recall@5")).toEqual(["–", "–"]);
  expect(screen.getByRole("table", { name: /Detection rate by failure mode/ })).toBeInTheDocument();
  expect(screen.queryByText(/Development models/)).not.toBeInTheDocument();
  expect(screen.getByText("No memory runs yet")).toBeInTheDocument();
});

test("without ablation runs the dashboard says how to make one", () => {
  render(<BenchmarkDashboard results={[]} />);
  expect(screen.getByText("No ablation runs yet")).toBeInTheDocument();
  expect(screen.getByText("No results files")).toBeInTheDocument();
});

test("a development run is marked, and an unreadable file is listed with the reason", () => {
  const dev = structuredClone(full1);
  dev.metadata.models = { fast: "dev/luna", strong: "dev/luna", embedding: "dev/embed" };
  render(
    <BenchmarkDashboard results={[summarise("dev.json", dev), summarise("broken.json", null)]} />,
  );
  expect(screen.getByText(/Development models: the strong tier was the fast model/)).toBeVisible();
  const files = screen.getByRole("table", { name: "Every results file the dashboard read" });
  expect(within(files).getByText(/Not recognised: not a JSON object/)).toBeInTheDocument();
  expect(within(files).getByText(/fast dev\/luna, strong dev\/luna/)).toBeInTheDocument();
});
