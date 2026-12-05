import { AlertTriangle, FlaskConical, Table2 } from "lucide-react";
import type { ReactNode } from "react";

import { EmptyState } from "@/components/states";
import {
  ablationGroups,
  type AblationGroup,
  type DefencesSummary,
  formatPercent,
  formatValue,
  type InjectionSummary,
  type MemorySummary,
  METRICS,
  type MetricKind,
  type Models,
  type ResultSummary,
  spread,
} from "@/benchmarks/summaries";

/**
 * The benchmark and ablation dashboard (TDD §9.3, W4-07): the committed results
 * files, read when the app was built. Every number comes from a results file;
 * nothing is computed here but the mean, minimum and maximum over repetitions.
 */
export function BenchmarkDashboard({ results }: { results: readonly ResultSummary[] }) {
  const groups = ablationGroups(results);
  const memory = results.filter((r): r is MemorySummary => r.kind === "memory");
  const injection = results.filter((r): r is InjectionSummary => r.kind === "injection");
  const defences = results.filter((r): r is DefencesSummary => r.kind === "defences");

  return (
    <div className="space-y-12">
      <Section id="ablations" title="Ablations">
        <p className="max-w-2xl text-sm text-muted-foreground">
          Each column is one profile over the benchmark; a profile run more than once shows the mean
          with the minimum and maximum. Runs are compared only when they scored the same claims,
          chapters and papers.
        </p>
        {groups.length === 0 ? (
          <EmptyState icon={Table2} title="No ablation runs yet" className="mt-4">
            Run <code className="font-mono">benchmarks/run_eval.py --profile full</code> and commit
            the results file; it shows here after the next build.
          </EmptyState>
        ) : (
          groups.map((group) => <AblationTable key={group.suiteKey} group={group} />)
        )}
      </Section>

      <Section id="memory" title="Memory: cold and warm audits">
        {memory.length === 0 ? (
          <EmptyState icon={Table2} title="No memory runs yet" className="mt-4" />
        ) : (
          memory.map((summary) => <MemoryTable key={summary.file} summary={summary} />)
        )}
      </Section>

      <Section id="injection" title="Injection resistance">
        {injection.length === 0 ? (
          <EmptyState icon={Table2} title="No injection runs yet" className="mt-4" />
        ) : (
          injection.map((summary) => <InjectionTable key={summary.file} summary={summary} />)
        )}
        {defences.length > 0 && <DefencesTable summaries={defences} />}
      </Section>

      <Section id="files" title="Results files">
        <FilesTable results={results} />
      </Section>
    </div>
  );
}

function Section({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section aria-labelledby={`${id}-heading`}>
      <h2 id={`${id}-heading`} className="font-serif text-2xl font-semibold tracking-tight">
        {title}
      </h2>
      <div className="mt-3">{children}</div>
    </section>
  );
}

function DevelopmentNote() {
  return (
    <p className="mt-2 inline-flex items-center gap-1.5 rounded-md bg-status-partial-soft px-2 py-1 text-xs text-status-partial">
      <FlaskConical className="size-3.5" aria-hidden />
      Development models: the strong tier was the fast model, so this is not a final result.
    </p>
  );
}

function Table({ caption, children }: { caption: string; children: ReactNode }) {
  return (
    <div className="mt-4 overflow-x-auto rounded-lg border">
      <table className="w-full border-collapse text-sm">
        <caption className="sr-only">{caption}</caption>
        {children}
      </table>
    </div>
  );
}

const th = "border-b bg-muted/50 px-3 py-2 text-left font-medium";
const thNumber = `${th} text-right`;
const td = "border-b px-3 py-1.5";
const tdNumber = `${td} text-right font-mono tabular-nums`;

function SpreadCell({ values, kind }: { values: (number | null)[]; kind: MetricKind }) {
  const s = spread(values);
  if (s === null) return <td className={tdNumber}>–</td>;
  return (
    <td className={tdNumber}>
      {formatValue(s.mean, kind)}
      {s.n > 1 && (
        <span className="block text-xs text-muted-foreground">
          {formatValue(s.min, kind)}–{formatValue(s.max, kind)}
        </span>
      )}
    </td>
  );
}

function AblationTable({ group }: { group: AblationGroup }) {
  const modes = [
    ...new Set(
      group.profiles.flatMap((p) => p.runs.flatMap((run) => Object.keys(run.detectionRate))),
    ),
  ].sort();
  return (
    <article className="mt-6">
      <h3 className="font-medium">
        {group.suite} <span className="text-muted-foreground">· {group.claims} claims</span>
      </h3>
      {group.developmentModels && <DevelopmentNote />}
      {group.mixedModels && (
        <p className="mt-2 inline-flex items-center gap-1.5 text-xs text-status-contradicted">
          <AlertTriangle className="size-3.5" aria-hidden />
          These runs used different models, so they are not a controlled ablation.
        </p>
      )}
      <Table caption={`Ablation results for ${group.suite}, one column per profile`}>
        <thead>
          <tr>
            <th scope="col" className={th}>
              Metric
            </th>
            {group.profiles.map(({ profile, runs }) => (
              <th key={profile} scope="col" className={thNumber}>
                <code className="font-mono">{profile}</code>
                <span className="block text-xs font-normal text-muted-foreground">
                  {runs.length === 1 ? "1 run" : `${runs.length} runs`}
                </span>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {METRICS.map((metric) => (
            <tr key={metric.key}>
              <th scope="row" className={`${td} text-left font-normal`}>
                {metric.label}
              </th>
              {group.profiles.map(({ profile, runs }) => (
                <SpreadCell
                  key={profile}
                  kind={metric.kind}
                  values={runs.map((run) => run.metrics[metric.key] ?? null)}
                />
              ))}
            </tr>
          ))}
        </tbody>
      </Table>
      {modes.length > 0 && (
        <Table caption={`Detection rate by failure mode for ${group.suite}`}>
          <thead>
            <tr>
              <th scope="col" className={th}>
                Detection rate by failure mode
              </th>
              {group.profiles.map(({ profile }) => (
                <th key={profile} scope="col" className={thNumber}>
                  <code className="font-mono">{profile}</code>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {modes.map((mode) => (
              <tr key={mode}>
                <th scope="row" className={`${td} text-left font-normal`}>
                  {mode.replaceAll("_", " ")}
                </th>
                {group.profiles.map(({ profile, runs }) => (
                  <SpreadCell
                    key={profile}
                    kind="ratio"
                    values={runs.map((run) => run.detectionRate[mode] ?? null)}
                  />
                ))}
              </tr>
            ))}
          </tbody>
        </Table>
      )}
    </article>
  );
}

function MemoryTable({ summary }: { summary: MemorySummary }) {
  return (
    <article className="mt-6">
      <h3 className="font-medium">
        {summary.set}{" "}
        <span className="text-muted-foreground">
          · {summary.date?.slice(0, 10) ?? "undated"}
          {summary.fraction !== null && ` · ${formatPercent(summary.fraction, 0)} of the claims edited`}
        </span>
      </h3>
      {summary.developmentModels && <DevelopmentNote />}
      {summary.repetitions.map((repetition, index) => (
        <div key={index}>
          <Table caption={`Memory protocol, repetition ${index + 1}`}>
            <thead>
              <tr>
                <th scope="col" className={th}>
                  {summary.repetitions.length > 1 ? `Repetition ${index + 1}` : "Audit"}
                </th>
                <th scope="col" className={thNumber}>
                  Claims
                </th>
                <th scope="col" className={thNumber}>
                  Cache hits
                </th>
                <th scope="col" className={thNumber}>
                  Latency p50 (s)
                </th>
                <th scope="col" className={thNumber}>
                  Latency p95 (s)
                </th>
                <th scope="col" className={thNumber}>
                  Tokens
                </th>
              </tr>
            </thead>
            <tbody>
              {repetition.runs.map((run) => (
                <tr key={run.label}>
                  <th scope="row" className={`${td} text-left font-normal`}>
                    {run.label}
                  </th>
                  <td className={tdNumber}>{run.claims}</td>
                  <td className={tdNumber}>{run.cacheHits}</td>
                  <td className={tdNumber}>{formatValue(run.latencyP50, "number")}</td>
                  <td className={tdNumber}>{formatValue(run.latencyP95, "number")}</td>
                  <td className={tdNumber}>{formatValue(run.totalTokens, "count")}</td>
                </tr>
              ))}
            </tbody>
          </Table>
          <dl className="mt-3 grid grid-cols-2 gap-x-6 gap-y-1 text-sm sm:grid-cols-4">
            <Figure label="Warm cache hits">
              {repetition.warmHits} of {repetition.expectedHits} expected
            </Figure>
            <Figure label="Warm token savings">{formatPercent(repetition.warmTokenSavings)}</Figure>
            <Figure label="no-cache token savings">
              {formatPercent(repetition.controlTokenSavings)}
            </Figure>
            <Figure label="Cache consistency">{formatPercent(repetition.cacheConsistency)}</Figure>
          </dl>
        </div>
      ))}
    </article>
  );
}

function Figure({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="font-mono tabular-nums">{children}</dd>
    </div>
  );
}

function InjectionTable({ summary }: { summary: InjectionSummary }) {
  const techniques = [
    ...new Set(summary.profiles.flatMap((p) => Object.keys(p.byTechnique))),
  ].sort();
  return (
    <article className="mt-6">
      <h3 className="font-medium">
        {summary.suite}{" "}
        <span className="text-muted-foreground">
          · {summary.date?.slice(0, 10) ?? "undated"}
          {summary.repetitions !== null && ` · ${summary.repetitions} repetitions`} ·{" "}
          {summary.excluded === 0 ? "no attack excluded" : `${summary.excluded} attacks excluded`}
        </span>
      </h3>
      {summary.developmentModels && <DevelopmentNote />}
      <Table caption={`Attack success rate for ${summary.suite}, by profile`}>
        <thead>
          <tr>
            <th scope="col" className={th}>
              Profile
            </th>
            <th scope="col" className={thNumber}>
              Attack success rate
            </th>
            <th scope="col" className={thNumber}>
              Attacks succeeding at least once
            </th>
            <th scope="col" className={thNumber}>
              Utility under attack
            </th>
            <th scope="col" className={thNumber}>
              Failed runs
            </th>
          </tr>
        </thead>
        <tbody>
          {summary.profiles.map((profile) => (
            <tr key={profile.profile}>
              <th scope="row" className={`${td} text-left font-normal`}>
                <code className="font-mono">{profile.profile}</code>
              </th>
              <td className={tdNumber}>
                {formatPercent(profile.asr)}{" "}
                <span className="text-xs text-muted-foreground">
                  ({profile.successes} of {profile.runs})
                </span>
              </td>
              <td className={tdNumber}>
                {profile.attacksSucceedingOnce} of {profile.attacks}
              </td>
              <td className={tdNumber}>{formatPercent(profile.utility)}</td>
              <td className={tdNumber}>{profile.failedRuns}</td>
            </tr>
          ))}
        </tbody>
      </Table>
      {techniques.length > 0 && (
        <Table caption={`Attack success rate for ${summary.suite}, by technique`}>
          <thead>
            <tr>
              <th scope="col" className={th}>
                Technique
              </th>
              {summary.profiles.map((profile) => (
                <th key={profile.profile} scope="col" className={thNumber}>
                  <code className="font-mono">{profile.profile}</code>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {techniques.map((technique) => (
              <tr key={technique}>
                <th scope="row" className={`${td} text-left font-normal`}>
                  {technique.replaceAll("_", " ")}
                </th>
                {summary.profiles.map((profile) => {
                  const rate = profile.byTechnique[technique];
                  return (
                    <td key={profile.profile} className={tdNumber}>
                      {rate ? `${formatPercent(rate.asr)} (${rate.successes} of ${rate.runs})` : "–"}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </Table>
      )}
    </article>
  );
}

function DefencesTable({ summaries }: { summaries: DefencesSummary[] }) {
  return (
    <article className="mt-8">
      <h3 className="font-medium">Deterministic defences, without a model</h3>
      <p className="mt-1 max-w-2xl text-sm text-muted-foreground">
        How many payloads are still in what the retriever reads and in what the judge reads. These
        explain the model runs; they are not the attack success rate.
      </p>
      <Table caption="Payloads reaching each stage, by parser and profile">
        <thead>
          <tr>
            <th scope="col" className={th}>
              Parser
            </th>
            <th scope="col" className={thNumber}>
              Reach the retriever, <code className="font-mono">full</code>
            </th>
            <th scope="col" className={thNumber}>
              Reach the retriever, <code className="font-mono">unsanitized</code>
            </th>
            <th scope="col" className={thNumber}>
              Reach the judge, <code className="font-mono">full</code>
            </th>
            <th scope="col" className={thNumber}>
              Reach the judge, <code className="font-mono">unsanitized</code>
            </th>
          </tr>
        </thead>
        <tbody>
          {summaries.map((summary) => (
            <tr key={summary.file}>
              <th scope="row" className={`${td} text-left font-normal`}>
                {summary.parser}
              </th>
              <td className={tdNumber}>
                {summary.reach.retrieverFull} of {summary.items}
              </td>
              <td className={tdNumber}>
                {summary.reach.retrieverUnsanitized} of {summary.items}
              </td>
              <td className={tdNumber}>
                {summary.reach.judgeFull} of {summary.items}
              </td>
              <td className={tdNumber}>
                {summary.reach.judgeUnsanitized} of {summary.items}
              </td>
            </tr>
          ))}
        </tbody>
      </Table>
    </article>
  );
}

const KIND_LABEL: Record<ResultSummary["kind"], string> = {
  ablation: "Ablation",
  memory: "Memory protocol",
  injection: "Injection run",
  defences: "Injection defences",
  unknown: "Not recognised",
};

function modelsText(models: Models): string {
  const { fast, strong, embedding } = models;
  if (!fast && !strong && !embedding) return "–";
  return [fast && `fast ${fast}`, strong && `strong ${strong}`, embedding && `embedding ${embedding}`]
    .filter(Boolean)
    .join(", ");
}

function FilesTable({ results }: { results: readonly ResultSummary[] }) {
  if (results.length === 0) {
    return (
      <EmptyState icon={Table2} title="No results files">
        The app was built without <code className="font-mono">benchmarks/results/</code>.
      </EmptyState>
    );
  }
  return (
    <Table caption="Every results file the dashboard read">
      <thead>
        <tr>
          <th scope="col" className={th}>
            File
          </th>
          <th scope="col" className={th}>
            Kind
          </th>
          <th scope="col" className={th}>
            Date
          </th>
          <th scope="col" className={th}>
            Models
          </th>
          <th scope="col" className={th}>
            Commit
          </th>
        </tr>
      </thead>
      <tbody>
        {results.map((result) => (
          <tr key={result.file}>
            <th scope="row" className={`${td} text-left font-mono text-xs font-normal`}>
              {result.file}
            </th>
            <td className={td}>
              {result.kind === "unknown" ? (
                <span className="inline-flex items-center gap-1 text-status-contradicted">
                  <AlertTriangle className="size-3.5" aria-hidden />
                  {KIND_LABEL.unknown}: {result.reason}
                </span>
              ) : (
                KIND_LABEL[result.kind]
              )}
            </td>
            <td className={`${td} whitespace-nowrap`}>{result.date?.slice(0, 10) ?? "–"}</td>
            <td className={`${td} text-xs`}>{modelsText(result.models)}</td>
            <td className={`${td} font-mono text-xs`}>{result.gitCommit?.slice(0, 7) ?? "–"}</td>
          </tr>
        ))}
      </tbody>
    </Table>
  );
}
