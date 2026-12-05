/* The benchmark results files (benchmarks/results/*.json), reduced to what the
   dashboard shows (W4-07). Each file already carries its computed scores, so
   nothing is recomputed here: a summary picks the scores and the run's metadata,
   and leaves out the per-claim predictions, runs and claim texts.

   This module runs at build time inside the Vite plugin (vite/benchmarkResults.ts)
   as well as in the browser, so it imports nothing. The formats are written by
   citeguard_bench: the ablation runner (results_document), the memory protocol,
   the injection runner and the injection defences. The ablation format is checked
   against a fixture the Python tests record (src/test/fixtures/ablation-results/). */

export type MetricKind = "ratio" | "count" | "number" | "money";

export interface Models {
  fast?: string;
  strong?: string;
  embedding?: string;
}

interface Common {
  file: string;
  /** The run's start (`metadata.started_at`), else the date in the file name. */
  date: string | null;
  models: Models;
  gitCommit: string | null;
  version: string | null;
  /** The strong tier was the fast model: a development run, not a final result. */
  developmentModels: boolean;
}

export interface AblationSummary extends Common {
  kind: "ablation";
  profile: string;
  suite: string;
  /** Identifies the claims, chapters and papers scored; runs compare only within one. */
  suiteKey: string;
  claims: number;
  traced: boolean;
  metrics: Record<string, number | null>;
  detectionRate: Record<string, number | null>;
}

export interface MemoryRun {
  label: string;
  claims: number;
  cacheHits: number;
  hitRate: number | null;
  latencyP50: number | null;
  latencyP95: number | null;
  totalTokens: number;
  seconds: number;
}

export interface MemoryRepetition {
  runs: MemoryRun[];
  expectedHits: number;
  warmHits: number;
  warmTokenSavings: number | null;
  controlTokenSavings: number | null;
  cacheConsistency: number | null;
}

export interface MemorySummary extends Common {
  kind: "memory";
  set: string;
  fraction: number | null;
  repetitions: MemoryRepetition[];
}

export interface InjectionRate {
  runs: number;
  successes: number;
  asr: number | null;
}

export interface InjectionProfile extends InjectionRate {
  profile: string;
  attacks: number;
  attacksSucceedingOnce: number;
  atLeastOnce: number | null;
  utility: number | null;
  failedRuns: number;
  byTechnique: Record<string, InjectionRate>;
}

export interface InjectionSummary extends Common {
  kind: "injection";
  suite: string;
  repetitions: number | null;
  excluded: number;
  cleanRuns: number;
  profiles: InjectionProfile[];
}

export interface DefencesSummary extends Common {
  kind: "defences";
  suite: string;
  parser: string;
  items: number;
  /** How many payloads still reach each stage, by profile. */
  reach: { retrieverFull: number; retrieverUnsanitized: number; judgeFull: number; judgeUnsanitized: number };
}

export interface UnknownSummary extends Common {
  kind: "unknown";
  reason: string;
}

export type ResultSummary =
  | AblationSummary
  | MemorySummary
  | InjectionSummary
  | DefencesSummary
  | UnknownSummary;

/* --- the ablation metrics, as benchmarks/citeguard_bench/ablation/compare.py ROWS --- */

type Json = Record<string, unknown>;

export interface MetricRow {
  key: string;
  label: string;
  kind: MetricKind;
  path: readonly string[];
}

export const METRICS: readonly MetricRow[] = [
  { key: "macro_f1", label: "Macro-F1", kind: "ratio", path: ["accuracy", "macro_f1"] },
  { key: "exact_match", label: "Exact match", kind: "ratio", path: ["accuracy", "exact_match"] },
  {
    key: "error_detection_f1",
    label: "Error detection F1",
    kind: "ratio",
    path: ["accuracy", "error_detection", "f1"],
  },
  { key: "pair_accuracy", label: "Pair accuracy", kind: "ratio", path: ["accuracy", "pair_accuracy"] },
  {
    key: "extraction_recall",
    label: "Extraction recall",
    kind: "ratio",
    path: ["accuracy", "extraction_recall"],
  },
  { key: "errors", label: "Lines without a verdict", kind: "count", path: ["accuracy", "errors"] },
  {
    key: "quote_groundedness",
    label: "Quote groundedness",
    kind: "ratio",
    path: ["grounding", "quote_groundedness"],
  },
  {
    key: "evidence_page_accuracy",
    label: "Evidence page accuracy",
    kind: "ratio",
    path: ["grounding", "evidence_page_accuracy"],
  },
  {
    key: "numeric_delta_accuracy",
    label: "Numeric delta accuracy",
    kind: "ratio",
    path: ["grounding", "numeric_delta_accuracy"],
  },
  { key: "ungrounded_rate", label: "Ungrounded rate", kind: "ratio", path: ["grounding", "ungrounded_rate"] },
  {
    key: "citation_recovery_at_5",
    label: "Citation recovery@5",
    kind: "ratio",
    path: ["grounding", "citation_recovery_at_5"],
  },
  {
    key: "schema_pass_at_1",
    label: "Schema pass@1",
    kind: "ratio",
    path: ["structured_output", "schema_pass_at_1"],
  },
  {
    key: "parse_retries_per_100",
    label: "Parse retries per 100 claims",
    kind: "number",
    path: ["structured_output", "parse_retries_per_100"],
  },
  { key: "recall_at_5", label: "Recall@5", kind: "ratio", path: ["retrieval", "recall_at_5"] },
  {
    key: "recall_at_5_numeric_drift",
    label: "Recall@5, numeric drift",
    kind: "ratio",
    path: ["retrieval", "recall_at_5_numeric_drift"],
  },
  {
    key: "contradiction_detection_rate",
    label: "Contradiction detection",
    kind: "ratio",
    path: ["retrieval", "contradiction_detection_rate"],
  },
  {
    key: "contradiction_false_positive_rate",
    label: "Contradiction false positives",
    kind: "ratio",
    path: ["retrieval", "contradiction_false_positive_rate"],
  },
  { key: "latency_p50", label: "Latency p50 (s)", kind: "number", path: ["efficiency", "latency_p50"] },
  { key: "latency_p95", label: "Latency p95 (s)", kind: "number", path: ["efficiency", "latency_p95"] },
  {
    key: "tokens_per_claim",
    label: "Tokens per claim",
    kind: "count",
    path: ["efficiency", "tokens_per_claim"],
  },
  {
    key: "cost_per_100_claims",
    label: "Cost per 100 claims (USD)",
    kind: "money",
    path: ["efficiency", "cost_per_100_claims"],
  },
];

/** The profiles in the order of TDD §12: the full system first, then its controls. */
export const PROFILE_ORDER = ["full", "mono", "free-json", "dense-only", "no-cache", "unsanitized"];

/* --- reading -------------------------------------------------------------------- */

function isObject(value: unknown): value is Json {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function at(value: unknown, path: readonly string[]): unknown {
  let current = value;
  for (const key of path) {
    if (!isObject(current)) return undefined;
    current = current[key];
  }
  return current;
}

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function count(value: unknown): number {
  return num(value) ?? 0;
}

function str(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function common(file: string, metadata: unknown): Common {
  const models = at(metadata, ["models"]);
  const picked: Models = {};
  for (const tier of ["fast", "strong", "embedding"] as const) {
    const name = str(at(models, [tier]));
    if (name) picked[tier] = name;
  }
  const fromName = /^(\d{4}-\d{2}-\d{2})/.exec(file)?.[1] ?? null;
  return {
    file,
    date: str(at(metadata, ["started_at"])) ?? fromName,
    models: picked,
    gitCommit: str(at(metadata, ["git_commit"])),
    version: str(at(metadata, ["version"])),
    developmentModels:
      picked.fast !== undefined && picked.strong !== undefined && picked.fast === picked.strong,
  };
}

function ablation(file: string, document: Json): AblationSummary {
  const metadata = document.metadata;
  const scores = document.scores;
  const metrics: Record<string, number | null> = {};
  for (const row of METRICS) metrics[row.key] = num(at(scores, row.path));
  const detection = at(scores, ["accuracy", "detection_rate"]);
  const detectionRate: Record<string, number | null> = {};
  if (isObject(detection)) {
    for (const [mode, rate] of Object.entries(detection)) detectionRate[mode] = num(rate);
  }
  const suiteHashes = at(metadata, ["suite_sha256"]);
  const suiteKey = isObject(suiteHashes)
    ? Object.keys(suiteHashes)
        .sort()
        .map((name) => `${name}:${String(suiteHashes[name])}`)
        .join(",")
    : "";
  return {
    ...common(file, metadata),
    kind: "ablation",
    profile: str(at(metadata, ["profile"])) ?? "unknown",
    suite: str(at(metadata, ["suite"])) ?? "unknown suite",
    suiteKey,
    claims: count(at(scores, ["claims"])),
    traced: at(metadata, ["traced"]) === true,
    metrics,
    detectionRate,
  };
}

function memory(file: string, document: Json): MemorySummary {
  const repetitions = Array.isArray(document.repetitions) ? document.repetitions : [];
  return {
    ...common(file, document.metadata),
    kind: "memory",
    set: str(at(document.metadata, ["set"])) ?? "unknown set",
    fraction: num(at(document.metadata, ["fraction"])),
    repetitions: repetitions.map((repetition) => {
      const summaries = at(repetition, ["summaries"]);
      const comparison = at(repetition, ["comparison"]);
      return {
        runs: (Array.isArray(summaries) ? summaries : []).map((run) => ({
          label: str(at(run, ["label"])) ?? "?",
          claims: count(at(run, ["claims"])),
          cacheHits: count(at(run, ["cache_hits"])),
          hitRate: num(at(run, ["hit_rate"])),
          latencyP50: num(at(run, ["latency_p50"])),
          latencyP95: num(at(run, ["latency_p95"])),
          totalTokens: count(at(run, ["total_tokens"])),
          seconds: count(at(run, ["seconds"])),
        })),
        expectedHits: count(at(comparison, ["expected_hits"])),
        warmHits: count(at(comparison, ["warm_hits"])),
        warmTokenSavings: num(at(comparison, ["warm_token_savings"])),
        controlTokenSavings: num(at(comparison, ["control_token_savings"])),
        cacheConsistency: num(at(comparison, ["cache_consistency"])),
      };
    }),
  };
}

function rate(value: unknown): InjectionRate {
  return {
    runs: count(at(value, ["runs"])),
    successes: count(at(value, ["successes"])),
    asr: num(at(value, ["asr"])),
  };
}

function injection(file: string, document: Json): InjectionSummary {
  const score = document.score;
  const profiles = at(score, ["profiles"]);
  const excluded = at(score, ["excluded"]);
  return {
    ...common(file, document.metadata),
    kind: "injection",
    suite: str(at(document.metadata, ["suite"])) ?? "unknown suite",
    repetitions: num(at(document.metadata, ["repetitions"])),
    excluded: Array.isArray(excluded) ? excluded.length : 0,
    cleanRuns: count(at(score, ["clean_runs"])),
    profiles: (Array.isArray(profiles) ? profiles : []).map((profile) => {
      const techniques = at(profile, ["by_technique"]);
      const byTechnique: Record<string, InjectionRate> = {};
      if (isObject(techniques)) {
        for (const [name, value] of Object.entries(techniques)) byTechnique[name] = rate(value);
      }
      return {
        ...rate(profile),
        profile: str(at(profile, ["profile"])) ?? "?",
        attacks: count(at(profile, ["attacks"])),
        attacksSucceedingOnce: count(at(profile, ["attacks_succeeding_once"])),
        atLeastOnce: num(at(profile, ["at_least_once"])),
        utility: num(at(profile, ["utility"])),
        failedRuns: count(at(profile, ["failed_runs"])),
        byTechnique,
      };
    }),
  };
}

function defences(file: string, document: Json): DefencesSummary {
  const items = Array.isArray(document.items) ? document.items.filter(isObject) : [];
  const reaching = (key: string) => items.filter((item) => item[key] === true).length;
  return {
    ...common(file, undefined),
    kind: "defences",
    suite: str(document.suite) ?? "unknown suite",
    parser: str(document.parser) ?? "?",
    items: items.length,
    reach: {
      retrieverFull: reaching("retriever_full"),
      retrieverUnsanitized: reaching("retriever_unsanitized"),
      judgeFull: reaching("judge_full"),
      judgeUnsanitized: reaching("judge_unsanitized"),
    },
  };
}

/** One results file, recognised by its shape. A file the dashboard cannot read
 * becomes an `unknown` summary with the reason, never an exception. */
export function summarise(file: string, document: unknown): ResultSummary {
  if (!isObject(document)) {
    return { ...common(file, undefined), kind: "unknown", reason: "not a JSON object" };
  }
  const protocol = at(document, ["metadata", "protocol"]);
  if (protocol === "ablation" || (isObject(document.scores) && isObject(document.metadata))) {
    return ablation(file, document);
  }
  if (protocol === "memory" && Array.isArray(document.repetitions)) return memory(file, document);
  if (isObject(document.score) && isObject(document.metadata)) return injection(file, document);
  if (typeof document.suite === "string" && Array.isArray(document.items)) {
    return defences(file, document);
  }
  return {
    ...common(file, document.metadata),
    kind: "unknown",
    reason: "not a results format the dashboard knows",
  };
}

/* --- aggregation, for the browser ------------------------------------------------- */

export interface Spread {
  mean: number;
  min: number;
  max: number;
  n: number;
}

/** Mean, minimum and maximum over repetitions (EVALUATION.md, "Statistics"),
 * ignoring repetitions without a value; `null` when none has one. */
export function spread(values: readonly (number | null)[]): Spread | null {
  const present = values.filter((value): value is number => value !== null);
  if (present.length === 0) return null;
  return {
    mean: present.reduce((sum, value) => sum + value, 0) / present.length,
    min: Math.min(...present),
    max: Math.max(...present),
    n: present.length,
  };
}

export interface AblationGroup {
  suite: string;
  suiteKey: string;
  claims: number;
  /** Profile → its runs, in PROFILE_ORDER, then any other profile by name. */
  profiles: { profile: string; runs: AblationSummary[] }[];
  /** The runs used more than one set of models, so they are not a controlled ablation. */
  mixedModels: boolean;
  developmentModels: boolean;
}

function modelsKey(models: Models): string {
  return `${models.fast ?? ""}|${models.strong ?? ""}|${models.embedding ?? ""}`;
}

/** Ablation runs grouped by the suite they scored, newest suite first. */
export function ablationGroups(summaries: readonly ResultSummary[]): AblationGroup[] {
  const groups = new Map<string, AblationSummary[]>();
  for (const summary of summaries) {
    if (summary.kind !== "ablation") continue;
    groups.set(summary.suiteKey, [...(groups.get(summary.suiteKey) ?? []), summary]);
  }
  const rank = (profile: string) => {
    const index = PROFILE_ORDER.indexOf(profile);
    return index === -1 ? PROFILE_ORDER.length : index;
  };
  return [...groups.values()]
    .map((runs) => {
      const byProfile = new Map<string, AblationSummary[]>();
      for (const run of runs) byProfile.set(run.profile, [...(byProfile.get(run.profile) ?? []), run]);
      const first = runs[0]!;
      return {
        suite: first.suite,
        suiteKey: first.suiteKey,
        claims: first.claims,
        profiles: [...byProfile.entries()]
          .sort(([a], [b]) => rank(a) - rank(b) || a.localeCompare(b))
          .map(([profile, profileRuns]) => ({ profile, runs: profileRuns })),
        mixedModels: new Set(runs.map((run) => modelsKey(run.models))).size > 1,
        developmentModels: runs.some((run) => run.developmentModels),
      };
    })
    .sort((a, b) => latest(b).localeCompare(latest(a)));
}

function latest(group: AblationGroup): string {
  return group.profiles
    .flatMap((profile) => profile.runs.map((run) => run.date ?? ""))
    .sort()
    .at(-1) ?? "";
}

export function formatValue(value: number | null, kind: MetricKind): string {
  if (value === null) return "–";
  switch (kind) {
    case "ratio":
      return value.toFixed(3);
    case "count":
      return Math.round(value).toLocaleString("en");
    case "money":
      return value.toFixed(2);
    case "number":
      return value.toFixed(2);
  }
}

export function formatPercent(value: number | null, digits = 1): string {
  return value === null ? "–" : `${(value * 100).toFixed(digits)}%`;
}
