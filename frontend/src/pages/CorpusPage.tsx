import { ArrowLeft, Library } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useParams } from "react-router";

import { AppShell } from "@/components/AppShell";
import { EmptyState, ErrorState, isNotFound, LoadingState, NotFoundState } from "@/components/states";
import { BibliographyCard } from "@/corpus/BibliographyCard";
import { CitedPapers } from "@/corpus/CitedPapers";
import {
  loadBibliography,
  saveBibliography,
  type LoadedBibliography,
} from "@/corpus/bibliography";
import type { BibEntry } from "@/corpus/bibtex";
import { MissingList, PaperList } from "@/corpus/PaperList";
import { POLL_INTERVAL_MS, usePapers } from "@/corpus/queries";
import { type Preset, UploadForm } from "@/corpus/UploadForm";
import { WorkerNotice } from "@/components/WorkerNotice";
import { useWaitingForWorker } from "@/lib/workers";
import { useProject } from "@/projects/queries";

/**
 * A project's reference papers (TDD §9.3, "Corpus", W3-07): the PDFs with their
 * ingestion state, polled while one is being indexed, the upload form, and the
 * thesis's .bib loaded in the browser to show which references lack a PDF, and
 * the papers a chapter cites, looked up and added after review (W4-01).
 */
export function CorpusPage({ pollIntervalMs = POLL_INTERVAL_MS }: { pollIntervalMs?: number }) {
  const { projectId = "" } = useParams();
  const project = useProject(projectId);
  const papers = usePapers(projectId, pollIntervalMs);
  const waiting = useWaitingForWorker(
    "ingest",
    papers.data?.some((paper) => paper.ingest_status === "PENDING") ?? false,
  );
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

  const notFound = isNotFound(project.error) || isNotFound(papers.error);

  return (
    <AppShell title={notFound ? "Project not found" : `Corpus · ${project.data?.title ?? "Project"}`}>
      <Link
        to={`/projects/${projectId}`}
        className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
      >
        <ArrowLeft className="size-4" aria-hidden />
        {project.data?.title ?? "Project"}
      </Link>
      {notFound ? (
        <NotFoundState title="Project not found" />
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
              {papers.isPending && <LoadingState label="Loading the papers…" />}
              {papers.isError && (
                <ErrorState error={papers.error} onRetry={() => void papers.refetch()} />
              )}
              {papers.data?.length === 0 && (
                <EmptyState icon={Library} title="No papers yet">
                  Add the PDF of each paper your thesis cites.
                </EmptyState>
              )}
              {papers.data && papers.data.length > 0 && (
                <>
                  {waiting && <WorkerNotice worker="ingest" />}
                  <PaperList papers={papers.data} bibKeys={bibKeys} waiting={waiting} />
                </>
              )}
            </section>
            {papers.data && <CitedPapers projectId={projectId} onUpload={add} />}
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
