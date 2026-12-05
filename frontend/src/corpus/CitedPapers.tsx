/* The papers a chapter cites, added after review (W4-01). The author picks a
   chapter and its .bib; the API lists the cited keys (POST …/papers/discover), the
   view looks each one up a few at a time (POST …/papers/lookup), and the author
   ticks the papers whose PDF address looks right. "Add" creates them
   (POST …/papers/import) and the ingest worker downloads and indexes each PDF.
   An exact match (arXiv ID or DOI) starts ticked; a title-only match does not. */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  CircleCheck,
  CircleSlash,
  CircleX,
  ExternalLink,
  FilePlus2,
  LoaderCircle,
  Search,
  TriangleAlert,
} from "lucide-react";
import { type FormEvent, type ReactNode, useEffect, useId, useRef, useState } from "react";

import { useProjectFiles } from "@/audit/runs";
import type { BibEntry } from "@/corpus/bibtex";
import { papersKey } from "@/corpus/queries";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api, ApiError, describeError, type DiscoveredEntry, type Paper, type PaperLookup } from "@/lib/api";
import { cn } from "@/lib/utils";
import { FormError } from "@/pages/LoginPage";

/** Lookups at a time: OpenAlex and arXiv are shared, polite-use APIs. */
export const LOOKUP_CONCURRENCY = 3;

const selectClass =
  "flex h-9 w-full min-w-0 rounded-md border border-input bg-card px-3 py-1 text-sm font-mono shadow-xs outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring";

type Lookup =
  | { state: "waiting" }
  | { state: "skipped" }
  | { state: "done"; result: PaperLookup }
  | { state: "failed"; message: string };

const lookupable = (entry: DiscoveredEntry) =>
  entry.in_bib && Boolean(entry.arxiv_id || entry.doi || (entry.title && entry.title.trim().length >= 10));

/** Ticked unless the author decided otherwise: only an exact match with a PDF. */
const tickedByDefault = (lookup: Lookup | undefined) =>
  lookup?.state === "done" && Boolean(lookup.result.pdf_url) && lookup.result.match !== "title";

const host = (url: string) => {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
};

function discoverError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === "discovery_unavailable") {
      return "This server cannot read chapters for their citations. Upload the PDFs one by one instead.";
    }
    if (error.code === "chapter_unreadable") return error.detail ?? describeError(error);
  }
  return describeError(error);
}

function lookupError(error: unknown): string {
  if (error instanceof ApiError && error.code === "discovery_unavailable") {
    return "Looking papers up is not available on this server.";
  }
  if (error instanceof ApiError && error.code === "lookup_failed") return "The lookup failed; try again later.";
  return describeError(error);
}

function importError(error: unknown): string {
  if (error instanceof ApiError && error.code === "duplicate_cite_key") {
    return error.detail ?? describeError(error);
  }
  return describeError(error);
}

function Status({ icon: Icon, tone, children }: { icon: typeof CircleCheck; tone?: string; children: ReactNode }) {
  return (
    <span className={cn("inline-flex items-start gap-1.5 text-xs", tone ?? "text-muted-foreground")}>
      <Icon className="mt-px size-3.5 shrink-0" aria-hidden />
      <span>{children}</span>
    </span>
  );
}

const MATCH: Record<NonNullable<PaperLookup["match"]>, string> = {
  arxiv: "matched by arXiv ID",
  doi: "matched by DOI",
  title: "matched by title only: check it",
};

function PdfCell({
  entry,
  lookup,
  added,
  hasBib,
  onUpload,
}: {
  entry: DiscoveredEntry;
  lookup: Lookup | undefined;
  added: boolean;
  hasBib: boolean;
  onUpload?: (entry: BibEntry) => void;
}) {
  if (entry.in_corpus) return <Status icon={CircleCheck} tone="text-status-supported">In the corpus</Status>;
  if (added) return <Status icon={CircleCheck} tone="text-status-supported">Added; downloading</Status>;
  const upload = onUpload && (
    <Button
      type="button"
      variant="link"
      size="sm"
      className="h-auto p-0 text-xs"
      onClick={() =>
        onUpload({
          key: entry.cite_key,
          type: "misc",
          title: entry.title ?? undefined,
          authors: entry.authors,
          year: entry.year ?? undefined,
          doi: entry.doi ?? undefined,
          arxiv: entry.arxiv_id ?? undefined,
        })
      }
      aria-label={`Upload the PDF of ${entry.cite_key}`}
    >
      Upload the PDF
    </Button>
  );
  if (!lookup || lookup.state === "skipped") {
    return (
      <div className="grid justify-items-start gap-1">
        <Status icon={CircleSlash}>
          {!hasBib ? "No .bib chosen" : !entry.in_bib ? "Not in the .bib" : "No identifier or title to look up"}
        </Status>
        {upload}
      </div>
    );
  }
  if (lookup.state === "waiting") {
    return (
      <Status icon={LoaderCircle} tone="text-muted-foreground [&_svg]:motion-safe:animate-spin">
        Looking up…
      </Status>
    );
  }
  if (lookup.state === "failed") return <Status icon={CircleX} tone="text-status-contradicted">{lookup.message}</Status>;
  const { result } = lookup;
  if (!result.found || !result.pdf_url) {
    return (
      <div className="grid justify-items-start gap-1">
        <Status icon={CircleSlash}>{result.found ? "No open-access PDF" : "Not found"}</Status>
        {upload}
      </div>
    );
  }
  const titleOnly = result.match === "title";
  return (
    <div className="grid justify-items-start gap-1">
      <a
        href={result.pdf_url}
        target="_blank"
        rel="noreferrer noopener"
        className="inline-flex items-center gap-1 font-mono text-xs underline-offset-2 hover:underline"
      >
        {result.pdf_source === "arxiv" ? "arXiv" : host(result.pdf_url)}
        <ExternalLink className="size-3" aria-hidden />
        <span className="sr-only">(opens the PDF in a new tab)</span>
      </a>
      {result.match && (
        <Status icon={titleOnly ? TriangleAlert : CircleCheck} tone={titleOnly ? "text-status-partial" : undefined}>
          {MATCH[result.match]}
        </Status>
      )}
    </div>
  );
}

export function CitedPapers({
  projectId,
  onUpload,
}: {
  projectId: string;
  onUpload?: (entry: BibEntry) => void;
}) {
  const id = useId();
  const queryClient = useQueryClient();
  const files = useProjectFiles(projectId);
  const listed = files.data?.items ?? [];
  const chapters = listed.filter((file) => /\.tex$/i.test(file.path));
  const bibs = listed.filter((file) => /\.bib$/i.test(file.path));
  const typed = files.isError || (files.isSuccess && chapters.length === 0);

  const [chapter, setChapter] = useState("");
  const [bib, setBib] = useState<string | null>(null);
  const chosenChapter = typed ? chapter : chapter || (chapters[0]?.path ?? "");
  const defaultBib = bibs.find((file) => file.path.endsWith("references.bib")) ?? bibs[0];
  const chosenBib = bib ?? (typed ? "" : (defaultBib?.path ?? ""));

  const [entries, setEntries] = useState<DiscoveredEntry[] | null>(null);
  const [usedBib, setUsedBib] = useState(false);
  const [lookups, setLookups] = useState<Record<string, Lookup>>({});
  const [ticks, setTicks] = useState<Record<string, boolean>>({});
  const [added, setAdded] = useState<Set<string>>(new Set());
  const run = useRef(0);
  useEffect(() => () => void (run.current += 1), []);

  /** Started from the discover answer, not from an effect, so each entry is
   * looked up once; a newer listing makes the older lookups' answers stale. */
  const lookUp = (found: DiscoveredEntry[]) => {
    const current = (run.current += 1);
    const queue = found.filter((entry) => !entry.in_corpus && lookupable(entry));
    setLookups(
      Object.fromEntries(
        found.map((entry) => [entry.cite_key, lookupable(entry) ? { state: "waiting" } : { state: "skipped" }]),
      ),
    );
    let next = 0;
    const worker = async () => {
      while (run.current === current && next < queue.length) {
        const entry = queue[next++]!;
        let value: Lookup;
        try {
          const result = await api.lookupPaper(projectId, {
            arxivId: entry.arxiv_id ?? undefined,
            doi: entry.doi ?? undefined,
            title: entry.title ?? undefined,
          });
          value = { state: "done", result };
        } catch (error) {
          value = { state: "failed", message: lookupError(error) };
        }
        if (run.current === current) setLookups((previous) => ({ ...previous, [entry.cite_key]: value }));
      }
    };
    for (let i = 0; i < LOOKUP_CONCURRENCY; i++) void worker();
  };

  const discover = useMutation({
    mutationFn: () => api.discoverPapers(projectId, chosenChapter.trim(), chosenBib.trim() || undefined),
    onSuccess: (found) => {
      setEntries(found);
      setUsedBib(Boolean(chosenBib.trim()));
      setTicks({});
      setAdded(new Set());
      importing.reset();
      lookUp(found);
    },
  });

  const ticked = (entry: DiscoveredEntry) => {
    const lookup = lookups[entry.cite_key];
    if (entry.in_corpus || added.has(entry.cite_key)) return false;
    if (lookup?.state !== "done" || !lookup.result.pdf_url) return false;
    return ticks[entry.cite_key] ?? tickedByDefault(lookup);
  };
  const chosen = (entries ?? []).filter(ticked);

  const importing = useMutation({
    mutationFn: () =>
      api.importPapers(
        projectId,
        chosen.map((entry) => {
          const result = (lookups[entry.cite_key] as { state: "done"; result: PaperLookup }).result;
          return {
            cite_key: entry.cite_key,
            pdf_url: result.pdf_url!,
            title: entry.title ?? result.title ?? undefined,
            year: entry.year ?? result.year ?? undefined,
            doi: entry.doi ?? result.doi ?? undefined,
          };
        }),
      ),
    onSuccess: (papers: Paper[]) => {
      setAdded((previous) => new Set([...previous, ...papers.map((paper) => paper.cite_key)]));
      queryClient.setQueryData<Paper[]>(papersKey(projectId), (current) =>
        [...(current ?? []), ...papers].sort((a, b) => (a.cite_key < b.cite_key ? -1 : 1)),
      );
      void queryClient.invalidateQueries({ queryKey: papersKey(projectId) });
    },
  });

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (chosenChapter.trim()) discover.mutate();
  };

  const pending = entries?.filter((entry) => lookups[entry.cite_key]?.state === "waiting").length ?? 0;
  const missing = entries?.filter((entry) => !entry.in_corpus).length ?? 0;

  return (
    <section aria-labelledby={`${id}-heading`} className="grid gap-4">
      <div>
        <h2 id={`${id}-heading`} className="font-serif text-xl font-semibold">
          Papers a chapter cites
        </h2>
        <p className="mt-1 text-sm text-muted-foreground">
          List the papers a chapter cites, check where each PDF would come from, and add the ones that look
          right. Their identifiers and titles are looked up in OpenAlex, Semantic Scholar and arXiv; the
          chapter's text is not sent.
        </p>
      </div>
      <form onSubmit={onSubmit} className="grid gap-3 sm:grid-cols-[1fr_1fr_auto] sm:items-end">
        <div className="grid gap-2">
          <Label htmlFor={`${id}-chapter`}>Chapter</Label>
          {typed ? (
            <Input
              id={`${id}-chapter`}
              value={chapter}
              onChange={(event) => setChapter(event.target.value)}
              placeholder="chapters/related-work.tex"
              className="font-mono"
            />
          ) : (
            <select
              id={`${id}-chapter`}
              value={chosenChapter}
              onChange={(event) => setChapter(event.target.value)}
              disabled={files.isPending}
              className={selectClass}
            >
              {files.isPending && <option value="">Loading the files…</option>}
              {chapters.map((file) => (
                <option key={file.path} value={file.path}>
                  {file.path}
                </option>
              ))}
            </select>
          )}
        </div>
        <div className="grid gap-2">
          <Label htmlFor={`${id}-bib`}>Bibliography</Label>
          {typed ? (
            <Input
              id={`${id}-bib`}
              value={chosenBib}
              onChange={(event) => setBib(event.target.value)}
              placeholder="references.bib"
              className="font-mono"
            />
          ) : (
            <select
              id={`${id}-bib`}
              value={chosenBib}
              onChange={(event) => setBib(event.target.value)}
              disabled={files.isPending}
              className={selectClass}
            >
              <option value="">None</option>
              {bibs.map((file) => (
                <option key={file.path} value={file.path}>
                  {file.path}
                </option>
              ))}
            </select>
          )}
        </div>
        <Button type="submit" variant="outline" disabled={!chosenChapter.trim() || discover.isPending}>
          {discover.isPending ? <LoaderCircle className="animate-spin" aria-hidden /> : <Search aria-hidden />}
          List the cited papers
        </Button>
      </form>
      {discover.isError && <FormError message={discoverError(discover.error)} />}

      {entries && entries.length === 0 && (
        <p className="text-sm text-muted-foreground">The chapter cites no papers.</p>
      )}
      {entries && entries.length > 0 && (
        <div className="grid gap-3">
          <p className="text-sm text-muted-foreground" aria-live="polite">
            {entries.length} cited {entries.length === 1 ? "paper" : "papers"}, {entries.length - missing} already in
            the corpus.{pending > 0 ? ` Looking up ${pending}…` : ""}
          </p>
          <div className="overflow-x-auto rounded-lg border">
            <table className="w-full text-sm">
              <caption className="sr-only">The cited papers and where their PDFs come from</caption>
              <thead className="bg-muted/40 text-left text-xs text-muted-foreground">
                <tr>
                  <th scope="col" className="w-10 px-3 py-2">
                    <span className="sr-only">Add</span>
                  </th>
                  <th scope="col" className="px-3 py-2 font-medium">
                    Cite key
                  </th>
                  <th scope="col" className="px-3 py-2 font-medium">
                    Paper
                  </th>
                  <th scope="col" className="px-3 py-2 font-medium">
                    PDF
                  </th>
                </tr>
              </thead>
              <tbody>
                {entries.map((entry) => {
                  const lookup = lookups[entry.cite_key];
                  const result = lookup?.state === "done" ? lookup.result : null;
                  const selectable =
                    !entry.in_corpus && !added.has(entry.cite_key) && Boolean(result?.pdf_url);
                  const title = entry.title ?? result?.title;
                  const authors = (entry.authors.length ? entry.authors : (result?.authors ?? [])).slice(0, 3);
                  const year = entry.year ?? result?.year;
                  return (
                    <tr key={entry.cite_key} data-testid={`cited-${entry.cite_key}`} className="border-t align-top">
                      <td className="px-3 py-2">
                        {selectable && (
                          <input
                            type="checkbox"
                            checked={ticked(entry)}
                            onChange={(event) =>
                              setTicks((previous) => ({ ...previous, [entry.cite_key]: event.target.checked }))
                            }
                            aria-label={`Add ${entry.cite_key}`}
                            className="size-4 accent-primary"
                          />
                        )}
                      </td>
                      <td className="px-3 py-2 font-mono text-xs break-all">{entry.cite_key}</td>
                      <td className="px-3 py-2">
                        {title ? <span className="font-serif">{title}</span> : <span className="text-muted-foreground">—</span>}
                        {(authors.length > 0 || year) && (
                          <span className="block text-xs text-muted-foreground">
                            {authors.join(", ")}
                            {authors.length > 0 && year ? " · " : ""}
                            {year ?? ""}
                          </span>
                        )}
                      </td>
                      <td className="px-3 py-2">
                        <PdfCell
                          entry={entry}
                          lookup={lookup}
                          added={added.has(entry.cite_key)}
                          hasBib={usedBib}
                          onUpload={onUpload}
                        />
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {importing.isError && <FormError message={importError(importing.error)} />}
          {importing.isSuccess && (
            <p role="status" className="text-sm">
              {importing.data.length} {importing.data.length === 1 ? "paper was" : "papers were"} added. The ingest
              worker downloads each PDF, then indexes it; the list above shows their progress.
            </p>
          )}
          <div className="flex flex-wrap items-center gap-3">
            <Button
              type="button"
              onClick={() => importing.mutate()}
              disabled={chosen.length === 0 || importing.isPending}
            >
              {importing.isPending ? <LoaderCircle className="animate-spin" aria-hidden /> : <FilePlus2 aria-hidden />}
              Add {chosen.length} {chosen.length === 1 ? "paper" : "papers"}
            </Button>
            <p className="text-xs text-muted-foreground">
              Open a link to check a paper before you add it. Papers without an open PDF are uploaded by hand.
            </p>
          </div>
        </div>
      )}
    </section>
  );
}
