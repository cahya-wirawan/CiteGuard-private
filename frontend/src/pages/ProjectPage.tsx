import { ArrowLeft, ChevronRight, Library, Network } from "lucide-react";
import { Link, useParams } from "react-router";

import { AuditRunList, StartAuditForm } from "@/audit/ProjectAudits";
import { AppShell } from "@/components/AppShell";
import { ApiError, describeError } from "@/lib/api";
import { FormError } from "@/pages/LoginPage";
import { useProject } from "@/projects/queries";

/** A project's page: start an audit, its runs (each opens the live workbench),
 * and the links to the corpus and the knowledge graph. */
export function ProjectPage({ runsPollMs }: { runsPollMs?: number } = {}) {
  const { projectId = "" } = useParams();
  const project = useProject(projectId);
  const missing = project.error instanceof ApiError && project.error.status === 404;

  return (
    <AppShell>
      <Link
        to="/projects"
        className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
      >
        <ArrowLeft className="size-4" aria-hidden />
        All projects
      </Link>
      {project.isPending && <p className="mt-6 text-sm text-muted-foreground">Loading…</p>}
      {missing && (
        <div className="mt-6">
          <h1 className="font-serif text-3xl font-semibold tracking-tight">Project not found</h1>
          <p className="mt-2 text-sm text-muted-foreground">
            It does not exist, or it belongs to another account.
          </p>
        </div>
      )}
      {project.isError && !missing && (
        <div className="mt-6">
          <FormError message={describeError(project.error)} />
        </div>
      )}
      {project.data && (
        <div className="mt-6">
          <h1 className="font-serif text-3xl font-semibold tracking-tight">{project.data.title}</h1>
          <div className="mt-6">
            <StartAuditForm projectId={project.data.id} />
          </div>
          <AuditRunList projectId={project.data.id} pollMs={runsPollMs} />
          <h2 className="mt-8 text-sm font-medium tracking-wide text-muted-foreground uppercase">
            Sources
          </h2>
          <Link
            to={`/projects/${project.data.id}/corpus`}
            className="mt-3 flex items-center justify-between gap-4 rounded-xl border bg-card px-5 py-4 transition-colors hover:bg-accent/60 focus-visible:bg-accent/60 focus-visible:outline-none"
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
            className="mt-3 flex items-center justify-between gap-4 rounded-xl border bg-card px-5 py-4 transition-colors hover:bg-accent/60 focus-visible:bg-accent/60 focus-visible:outline-none"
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
