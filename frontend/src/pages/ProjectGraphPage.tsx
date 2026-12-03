import { useQuery } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router";

import type { ExplorerRelation } from "@/audit/graph";
import { AppShell } from "@/components/AppShell";
import { ErrorState, isNotFound, LoadingState, NotFoundState } from "@/components/states";
import { GraphExplorer, RELATION_FILTERS } from "@/graph/GraphExplorer";
import { api } from "@/lib/api";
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
  const notFound = isNotFound(project.error) || isNotFound(graph.error);

  return (
    <AppShell
      title={notFound ? "Project not found" : `Knowledge graph · ${project.data?.title ?? "Project"}`}
    >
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
        <>
          <h1 className="mt-6 font-serif text-3xl font-semibold tracking-tight">Knowledge graph</h1>
          <p className="mt-2 max-w-2xl text-sm text-muted-foreground">
            The indexed papers, which paper cites which, the results they report and the results
            that disagree across papers.
          </p>
          <div className="mt-6">
            {graph.isPending && <LoadingState label="Loading the knowledge graph…" />}
            {graph.isError && (
              <ErrorState
                error={graph.error}
                onRetry={() => void graph.refetch()}
                unavailable="The knowledge graph is not reachable right now; try again later."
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
