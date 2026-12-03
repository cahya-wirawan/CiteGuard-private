import { useQuery } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router";

import type { ExplorerRelation } from "@/audit/graph";
import { AppShell } from "@/components/AppShell";
import { GraphExplorer, RELATION_FILTERS } from "@/graph/GraphExplorer";
import { api, ApiError, describeError } from "@/lib/api";
import { FormError } from "@/pages/LoginPage";
import { useProject } from "@/projects/queries";

export const projectGraphKey = (projectId: string) => ["project-graph", projectId] as const;

/**
 * The project's knowledge graph (TDD §9.3, W3-08): `GET /projects/{id}/graph`
 * with every relation, fetched once and filtered in the browser.
 */
export function ProjectGraphPage() {
  const { projectId = "" } = useParams();
  const project = useProject(projectId);
  const graph = useQuery({
    queryKey: projectGraphKey(projectId),
    queryFn: () => api.projectGraph(projectId),
  });
  const [relations, setRelations] = useState<ExplorerRelation[]>(
    RELATION_FILTERS.map((f) => f.relation),
  );
  const notFound =
    (project.error instanceof ApiError && project.error.status === 404) ||
    (graph.error instanceof ApiError && graph.error.status === 404);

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
        <>
          <h1 className="mt-6 font-serif text-3xl font-semibold tracking-tight">Knowledge graph</h1>
          <p className="mt-2 max-w-2xl text-sm text-muted-foreground">
            The indexed papers, which paper cites which, the results they report and the results
            that disagree across papers.
          </p>
          <div className="mt-6">
            {graph.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
            {graph.isError && (
              <FormError
                message={
                  graph.error instanceof ApiError && graph.error.status === 503
                    ? "The knowledge graph is not reachable right now; try again later."
                    : describeError(graph.error)
                }
              />
            )}
            {graph.data && (
              <GraphExplorer
                graph={graph.data}
                relations={relations}
                onRelationsChange={setRelations}
              />
            )}
          </div>
        </>
      )}
    </AppShell>
  );
}
