import { ArrowLeft } from "lucide-react";
import { Link, useParams } from "react-router";

import { AppShell } from "@/components/AppShell";
import { ApiError, describeError } from "@/lib/api";
import { FormError } from "@/pages/LoginPage";
import { useProject } from "@/projects/queries";

/** A project's page. The live audit workbench replaces the placeholder in W3-03. */
export function ProjectPage() {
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
          <p className="mt-6 rounded-xl border border-dashed px-6 py-12 text-center text-sm text-muted-foreground">
            The audit workbench for this project comes in a later release.
          </p>
        </div>
      )}
    </AppShell>
  );
}
