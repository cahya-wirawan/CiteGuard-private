import { ArrowLeft, ChevronRight, Library, Network } from "lucide-react";
import { Link, useParams } from "react-router";

import { AuditRunList, StartAuditForm } from "@/audit/ProjectAudits";
import { AppShell } from "@/components/AppShell";
import { ErrorState, isNotFound, LoadingState, NotFoundState } from "@/components/states";
import { GettingStarted } from "@/projects/GettingStarted";
import { useProject } from "@/projects/queries";

/** A project's page: start an audit, its runs (each opens the live workbench),
 * and the links to the corpus and the knowledge graph. */
export function ProjectPage({ runsPollMs }: { runsPollMs?: number } = {}) {
  const { projectId = "" } = useParams();
  const project = useProject(projectId);
  const missing = isNotFound(project.error);

  return (
    <AppShell title={project.data?.title ?? (missing ? "Project not found" : "Project")}>
      <Link
        to="/projects"
        className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
      >
        <ArrowLeft className="size-4" aria-hidden />
        All projects
      </Link>
      {project.isPending && <LoadingState label="Loading the project…" className="mt-6" />}
      {missing && <NotFoundState title="Project not found" />}
      {project.isError && !missing && (
        <ErrorState error={project.error} onRetry={() => void project.refetch()} className="mt-6" />
      )}
      {project.data && (
        <div className="mt-6">
          <h1 className="font-serif text-3xl font-semibold tracking-tight">{project.data.title}</h1>
          <div className="mt-6 grid gap-6">
            <GettingStarted projectId={project.data.id} />
            <StartAuditForm projectId={project.data.id} />
          </div>
          <AuditRunList projectId={project.data.id} pollMs={runsPollMs} />
          <h2 className="mt-8 text-sm font-medium tracking-wide text-muted-foreground uppercase">
            Sources
          </h2>
          <Link
            to={`/projects/${project.data.id}/corpus`}
            className="mt-3 flex items-center justify-between gap-4 rounded-xl border bg-card px-5 py-4 transition-colors hover:bg-accent/60 focus-visible:bg-accent/60 focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring focus-visible:ring-inset"
          >
            <span className="flex items-center gap-3">
              <Library className="size-5 text-muted-foreground" aria-hidden />
              <span>
                <span className="block font-medium">Corpus</span>
                <span className="text-sm text-muted-foreground">
                  The cited papers' PDFs and their indexing
                </span>
              </span>
            </span>
            <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />
          </Link>
          <Link
            to={`/projects/${project.data.id}/graph`}
            className="mt-3 flex items-center justify-between gap-4 rounded-xl border bg-card px-5 py-4 transition-colors hover:bg-accent/60 focus-visible:bg-accent/60 focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring focus-visible:ring-inset"
          >
            <span className="flex items-center gap-3">
              <Network className="size-5 text-muted-foreground" aria-hidden />
              <span>
                <span className="block font-medium">Knowledge graph</span>
                <span className="text-sm text-muted-foreground">
                  Citations, reported results and conflicts between the papers
                </span>
              </span>
            </span>
            <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />
          </Link>
        </div>
      )}
    </AppShell>
  );
}
