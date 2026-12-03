import { ArrowLeft, Library } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useParams } from "react-router";

import { AppShell } from "@/components/AppShell";
import { BibliographyCard } from "@/corpus/BibliographyCard";
import {
  loadBibliography,
  saveBibliography,
  type LoadedBibliography,
} from "@/corpus/bibliography";
import type { BibEntry } from "@/corpus/bibtex";
import { MissingList, PaperList } from "@/corpus/PaperList";
import { POLL_INTERVAL_MS, usePapers } from "@/corpus/queries";
import { type Preset, UploadForm } from "@/corpus/UploadForm";
import { ApiError, describeError } from "@/lib/api";
import { FormError } from "@/pages/LoginPage";
import { useProject } from "@/projects/queries";

/**
 * A project's reference papers (TDD §9.3, "Corpus", W3-07): the PDFs with their
 * ingestion state, polled while one is being indexed, the upload form, and the
 * thesis's .bib loaded in the browser to show which references lack a PDF.
 */
export function CorpusPage({ pollIntervalMs = POLL_INTERVAL_MS }: { pollIntervalMs?: number }) {
  const { projectId = "" } = useParams();
  const project = useProject(projectId);
  const papers = usePapers(projectId, pollIntervalMs);
  const [bibliography, setBibliography] = useState<LoadedBibliography | null>(() =>
    loadBibliography(projectId),
  );
  const [preset, setPreset] = useState<Preset | null>(null);

  const keys = useMemo(
    () => new Set((papers.data ?? []).map((paper) => paper.cite_key)),
    [papers.data],
  );
  const entries = bibliography?.entries ?? [];
  const missing = useMemo(() => entries.filter((entry) => !keys.has(entry.key)), [entries, keys]);
  const bibKeys = useMemo(
    () => (bibliography ? new Set(bibliography.entries.map((entry) => entry.key)) : undefined),
    [bibliography],
  );

  const load = (value: LoadedBibliography | null) => {
    setBibliography(value);
    saveBibliography(projectId, value);
  };
  const add = (entry: BibEntry) => setPreset({ entry, nonce: Date.now() });

  const notFound =
    (project.error instanceof ApiError && project.error.status === 404) ||
    (papers.error instanceof ApiError && papers.error.status === 404);

  return (
    <AppShell>
      <Link
        to={`/projects/${projectId}`}
        className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
      >
        <ArrowLeft className="size-4" aria-hidden />
        {project.data?.title ?? "Project"}
      </Link>
      {notFound ? (
        <div className="mt-6">
          <h1 className="font-serif text-3xl font-semibold tracking-tight">Project not found</h1>
          <p className="mt-2 text-sm text-muted-foreground">
            It does not exist, or it belongs to another account.
          </p>
        </div>
      ) : (
        <div className="mt-6 grid gap-10 md:grid-cols-[1fr_20rem]">
          <div className="grid content-start gap-8">
            <section aria-labelledby="papers-heading" className="grid gap-4">
              <div>
                <h1 id="papers-heading" className="font-serif text-3xl font-semibold tracking-tight">
                  Corpus
                </h1>
                <p className="mt-1 text-sm text-muted-foreground">
                  The papers your claims are checked against. Each PDF is parsed, split into
                  passages with their page numbers and added to the project's knowledge graph.
                </p>
              </div>
              {papers.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
              {papers.isError && <FormError message={describeError(papers.error)} />}
              {papers.data?.length === 0 && (
                <div className="rounded-xl border border-dashed px-6 py-12 text-center">
                  <Library className="mx-auto size-6 text-muted-foreground" aria-hidden />
                  <p className="mt-3 font-medium">No papers yet</p>
                  <p className="mt-1 text-sm text-muted-foreground">
                    Add the PDF of each paper your thesis cites.
                  </p>
                </div>
              )}
              {papers.data && papers.data.length > 0 && (
                <PaperList papers={papers.data} bibKeys={bibKeys} />
              )}
            </section>
            {bibliography && papers.data && (
              <section aria-labelledby="missing-heading" className="grid gap-3">
                <h2 id="missing-heading" className="font-serif text-xl font-semibold">
                  Without a PDF{" "}
                  <span className="text-base font-normal text-muted-foreground">
                    ({missing.length})
                  </span>
                </h2>
                <MissingList entries={missing} onAdd={add} />
              </section>
            )}
          </div>
          <div className="grid content-start gap-6">
            <UploadForm
              projectId={projectId}
              candidates={missing}
              entries={entries}
              preset={preset}
            />
            <BibliographyCard
              bibliography={bibliography}
              missing={missing.length}
              onLoad={load}
            />
          </div>
        </div>
      )}
    </AppShell>
  );
}
