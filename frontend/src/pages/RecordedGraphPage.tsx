/* The knowledge-graph explorer over the recorded project graph
   (src/test/fixtures/project-graph.json), routed at /dev/graph in the
   development server only, like the recorded workbench. */

import { useState } from "react";

import type { ExplorerRelation, ProjectGraph } from "@/audit/graph";
import { AppShell } from "@/components/AppShell";
import { GraphExplorer, RELATION_FILTERS } from "@/graph/GraphExplorer";
import recorded from "@/test/fixtures/project-graph.json";

export default function RecordedGraphPage() {
  const [relations, setRelations] = useState<ExplorerRelation[]>(
    RELATION_FILTERS.map((f) => f.relation),
  );
  return (
    <AppShell>
      <h1 className="font-serif text-3xl font-semibold tracking-tight">
        Knowledge graph{" "}
        <span className="rounded-full border border-dashed px-2 py-0.5 align-middle font-sans text-xs font-normal tracking-normal text-muted-foreground">
          Recorded data
        </span>
      </h1>
      <div className="mt-6">
        <GraphExplorer
          graph={recorded as ProjectGraph}
          relations={relations}
          onRelationsChange={setRelations}
        />
      </div>
    </AppShell>
  );
}
