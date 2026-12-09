/* The project page's audits (W3-03): start an audit of a chapter, and the
   project's runs, newest first, each opening the live workbench.

   The chapter is chosen from the project's files when the API can list them
   (GET /projects/{id}/files): the project directory's and the uploaded ones.
   "Upload or paste a chapter" adds one, or a whole project from a .zip
   (src/audit/ChapterUpload.tsx), and selects it; without a listing the path is
   typed. Every audit started here runs the
   full system (the API allows no other profile). */

import { CircleAlert, CircleCheck, FilePlus2, FileSearch, Loader2, Play } from "lucide-react";
import { type FormEvent, useId, useState } from "react";
import { Link, useNavigate } from "react-router";

import { ChapterUpload, DeleteUpload, isUploaded } from "@/audit/ChapterUpload";
import { active, useAudits, useProjectFiles, useStartAudit } from "@/audit/runs";
import { AUDIT_FORM_ID } from "@/projects/GettingStarted";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { WorkerNotice } from "@/components/WorkerNotice";
import { ApiError, type AuditRunListItem, describeError, type SkippedFile, type UploadedProject } from "@/lib/api";
import { cn } from "@/lib/utils";
import { useWaitingForWorker } from "@/lib/workers";
import { FormError } from "@/pages/LoginPage";

const isChapter = (path: string) => /\.(tex|md)$/i.test(path);
const isBib = (path: string) => /\.bib$/i.test(path);

const SKIP_REASON: Record<SkippedFile["reason"], string> = {
  not_utf8: "not UTF-8 text",
  empty: "empty",
  too_large: "larger than 5 MB",
  duplicate: "same name as another file",
  unsafe_path: "its path cannot be kept",
  symlink: "a link",
  encrypted: "encrypted",
  unsupported_compression: "compressed in a way the server cannot read",
};

/** The chapter to select after a project upload: the first one inside a folder,
 * where a thesis usually keeps its chapters (the top-level file is mostly
 * \input lines), else the first one. */
export function projectChapter(uploaded: UploadedProject): string | undefined {
  const chapters = uploaded.items.map((file) => file.path).filter(isChapter);
  return chapters.find((path) => path.split("/").length > 3) ?? chapters[0];
}

function ProjectSummary({ uploaded }: { uploaded: UploadedProject }) {
  const kept = uploaded.items.length;
  return (
    <div role="status" className="grid gap-1 rounded-md border bg-muted/30 p-3 text-sm">
      <p>
        Added {kept} {kept === 1 ? "file" : "files"} from the project
        {uploaded.ignored > 0 && `; ${uploaded.ignored} other ${uploaded.ignored === 1 ? "entry was" : "entries were"} left out`}
        . Choose the chapter to audit below.
      </p>
      {uploaded.skipped.length > 0 && (
        <>
          <p className="text-muted-foreground">Not added:</p>
          <ul className="grid gap-0.5 text-muted-foreground">
            {uploaded.skipped.map((file) => (
              <li key={`${file.path}:${file.reason}`}>
                <span className="font-mono text-xs break-all">{file.path}</span>, {SKIP_REASON[file.reason]}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

const selectClass =
  "flex h-9 w-full min-w-0 rounded-md border border-input bg-card px-3 py-1 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring";

function startError(error: unknown): string {
  if (error instanceof ApiError) {
    switch (error.code) {
      case "chapter_not_found":
        return error.detail ?? "The chapter is not in the project directory.";
      case "broker_unavailable":
        return "The audit queue is not available, so no audit was started. Try again in a moment.";
    }
  }
  return describeError(error);
}

export function StartAuditForm({ projectId }: { projectId: string }) {
  const id = useId();
  const navigate = useNavigate();
  const files = useProjectFiles(projectId);
  const start = useStartAudit(projectId);
  const listed = files.data?.items ?? [];
  const chapters = listed.filter((file) => isChapter(file.path));
  const bibs = listed.filter((file) => isBib(file.path));
  // Without a listing (the API cannot read the project directory) the path is typed.
  const typed = files.isError || (files.isSuccess && chapters.length === 0);

  const [chapter, setChapter] = useState("");
  const [bib, setBib] = useState<string | null>(null);
  const [section, setSection] = useState("");
  // Open by default when there is no chapter to choose yet; null until toggled.
  const [adding, setAdding] = useState<boolean | null>(null);
  const [project, setProject] = useState<UploadedProject | null>(null);
  const showUpload = adding ?? (files.isSuccess && chapters.length === 0);
  const chosenChapter = typed ? chapter : chapter || (chapters[0]?.path ?? "");
  const defaultBib = bibs.find((file) => file.path.endsWith("references.bib")) ?? bibs[0];
  const chosenBib = bib ?? (typed ? "" : (defaultBib?.path ?? ""));

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (!chosenChapter.trim()) return;
    start.mutate(
      {
        filePath: chosenChapter.trim(),
        sectionHeading: section.trim() || undefined,
        bibPath: chosenBib.trim() || undefined,
      },
      { onSuccess: (run) => void navigate(`/projects/${projectId}/audits/${run.id}`) },
    );
  };

  return (
    <Card id={AUDIT_FORM_ID} tabIndex={-1} className="focus:outline-none focus-visible:ring-[3px] focus-visible:ring-ring">
      <CardHeader>
        <CardTitle>Audit a chapter</CardTitle>
        <CardDescription>
          Every cited sentence is checked against its paper. The workbench opens and fills in claim
          by claim.
        </CardDescription>
      </CardHeader>
      <CardContent className="grid gap-4">
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-expanded={showUpload}
          onClick={() => setAdding(!showUpload)}
          className="justify-self-start"
        >
          <FilePlus2 aria-hidden />
          Upload or paste a chapter
        </Button>
        {showUpload && (
          <ChapterUpload
            projectId={projectId}
            onUploaded={(uploaded) => {
              setChapter(uploaded.chapter.path);
              if (uploaded.bibliography) setBib(uploaded.bibliography.path);
              setProject(null);
              setAdding(false);
            }}
            onProjectUploaded={(uploaded) => {
              const chosen = projectChapter(uploaded);
              if (chosen) setChapter(chosen);
              const bibs = uploaded.items.map((file) => file.path).filter(isBib);
              const projectBib = bibs.find((path) => path.endsWith("/references.bib")) ?? bibs[0];
              if (projectBib) setBib(projectBib);
              setProject(uploaded);
              setAdding(false);
            }}
          />
        )}
        {project && !showUpload && <ProjectSummary uploaded={project} />}
        <form onSubmit={onSubmit} className="grid gap-4 sm:grid-cols-2">
          <div className="grid content-start gap-2">
            <Label htmlFor={`${id}-chapter`}>Chapter</Label>
            {typed ? (
              <Input
                id={`${id}-chapter`}
                value={chapter}
                onChange={(event) => setChapter(event.target.value)}
                placeholder="chapters/related-work.tex"
                className="font-mono"
                required
              />
            ) : (
              <select
                id={`${id}-chapter`}
                value={chosenChapter}
                onChange={(event) => setChapter(event.target.value)}
                disabled={files.isPending}
                className={cn(selectClass, "font-mono")}
              >
                {files.isPending && <option value="">Loading the files…</option>}
                {chapters.map((file) => (
                  <option key={file.path} value={file.path}>
                    {file.path}
                  </option>
                ))}
              </select>
            )}
            {!typed && isUploaded(chosenChapter) && (
              <DeleteUpload
                key={chosenChapter}
                projectId={projectId}
                path={chosenChapter}
                onDeleted={() => {
                  setChapter("");
                  // Open the upload panel again if no chapter is left.
                  setAdding(null);
                }}
              />
            )}
            {typed && (
              <p className="text-xs text-muted-foreground">
                {files.isError
                  ? "The project's files cannot be listed here; type the chapter's path in the project directory."
                  : "The project has no chapter yet: upload or paste one above, or type its path in the project directory."}
              </p>
            )}
          </div>
          <div className="grid content-start gap-2">
            <Label htmlFor={`${id}-bib`}>Bibliography</Label>
            {typed ? (
              <Input
                id={`${id}-bib`}
                value={chosenBib}
                onChange={(event) => setBib(event.target.value)}
                placeholder="references.bib (optional)"
                className="font-mono"
              />
            ) : (
              <select
                id={`${id}-bib`}
                value={chosenBib}
                onChange={(event) => setBib(event.target.value)}
                disabled={files.isPending}
                className={cn(selectClass, "font-mono")}
              >
                <option value="">None</option>
                {bibs.map((file) => (
                  <option key={file.path} value={file.path}>
                    {file.path}
                  </option>
                ))}
              </select>
            )}
            {!typed && isUploaded(chosenBib) && (
              <DeleteUpload
                key={chosenBib}
                projectId={projectId}
                path={chosenBib}
                onDeleted={() => setBib(null)}
              />
            )}
          </div>
          <div className="grid gap-2 sm:col-span-2">
            <Label htmlFor={`${id}-section`}>Section (optional)</Label>
            <Input
              id={`${id}-section`}
              value={section}
              onChange={(event) => setSection(event.target.value)}
              placeholder="Audit only this section, e.g. Retrieval for Verification"
            />
          </div>
          <div className="flex flex-col gap-3 sm:col-span-2">
            {start.isError && <FormError message={startError(start.error)} />}
            <Button type="submit" disabled={start.isPending || !chosenChapter.trim()} className="self-start">
              {start.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <Play aria-hidden />}
              Start the audit
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}

const STATUS_TEXT: Record<AuditRunListItem["status"], string> = {
  QUEUED: "Queued",
  RUNNING: "Running",
  COMPLETED: "Completed",
  FAILED: "Failed",
};

function RunStatus({ run }: { run: AuditRunListItem }) {
  const Icon =
    run.status === "COMPLETED" ? CircleCheck : run.status === "FAILED" ? CircleAlert : Loader2;
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium",
        run.status === "COMPLETED" && "bg-status-supported-soft text-status-supported",
        run.status === "FAILED" && "bg-status-contradicted-soft text-status-contradicted",
        (run.status === "QUEUED" || run.status === "RUNNING") && "bg-muted text-muted-foreground",
      )}
    >
      <Icon
        className={cn(
          "size-3.5",
          (run.status === "QUEUED" || run.status === "RUNNING") &&
            "animate-spin motion-reduce:animate-none",
        )}
        aria-hidden
      />
      {STATUS_TEXT[run.status]}
    </span>
  );
}

const when = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

export function AuditRunList({ projectId, pollMs }: { projectId: string; pollMs?: number }) {
  const runs = useAudits(projectId, pollMs);
  // A run left RUNNING by a worker that stopped is redelivered to the next one.
  const waiting = useWaitingForWorker("audit", runs.data?.some(active) ?? false);
  return (
    <section aria-labelledby="audits-heading" className="mt-8">
      <h2 id="audits-heading" className="text-sm font-medium tracking-wide text-muted-foreground uppercase">
        Audits
      </h2>
      {runs.isPending && <LoadingState label="Loading the audits…" className="mt-3" />}
      {runs.isError && (
        <ErrorState error={runs.error} onRetry={() => void runs.refetch()} className="mt-3" />
      )}
      {runs.data?.length === 0 && (
        <EmptyState icon={FileSearch} title="No audits yet" className="mt-3 py-8">
          Start one above.
        </EmptyState>
      )}
      {waiting && <WorkerNotice worker="audit" className="mt-3" />}
      {runs.data && runs.data.length > 0 && (
        <ul aria-labelledby="audits-heading" className="mt-3 divide-y rounded-xl border bg-card">
          {runs.data.map((run) => (
            <li key={run.id}>
              <Link
                to={`/projects/${projectId}/audits/${run.id}`}
                className="flex flex-wrap items-center gap-x-4 gap-y-1 px-5 py-3 transition-colors hover:bg-accent/60 focus-visible:bg-accent/60 focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring focus-visible:ring-inset"
              >
                <RunStatus run={run} />
                <span className="font-mono text-sm">{run.file_path}</span>
                {run.section_heading && (
                  <span className="text-sm text-muted-foreground">§ {run.section_heading}</span>
                )}
                <span className="ml-auto text-xs text-muted-foreground">
                  {run.claims_total !== null && `${run.claims_total} claims · `}
                  {when(run.created_at)}
                </span>
                {run.error && (
                  <span className="w-full text-xs text-status-contradicted">{run.error}</span>
                )}
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
