import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, type Paper, type PaperUpload } from "@/lib/api";

/** How often the list is fetched again while a paper is being ingested or its
 * knowledge graph built. Each takes a minute or more per paper (TDD §5.0), and the
 * ingest worker publishes no progress events, so the view polls the list instead of
 * listening (W3-07). */
export const POLL_INTERVAL_MS = 3000;

/** The ingest worker still has work for this paper: its chunks or its graph. */
export const inProgress = (paper: Paper): boolean =>
  paper.ingest_status === "PENDING" ||
  (paper.ingest_status === "INDEXED" && paper.graph_status === "PENDING");

export const papersKey = (projectId: string) => ["papers", projectId] as const;

export function usePapers(projectId: string, pollIntervalMs = POLL_INTERVAL_MS) {
  return useQuery({
    queryKey: papersKey(projectId),
    queryFn: () => api.listPapers(projectId),
    refetchInterval: (query) =>
      query.state.data?.some(inProgress) ? pollIntervalMs : false,
  });
}

export function useUploadPaper(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (upload: PaperUpload) => api.uploadPaper(projectId, upload),
    onSuccess: (paper) => {
      // Shown at once, in cite key order like the list; polling starts with it.
      queryClient.setQueryData<Paper[]>(papersKey(projectId), (papers) =>
        papers
          ? [...papers, paper].sort((a, b) => (a.cite_key < b.cite_key ? -1 : 1))
          : [paper],
      );
      void queryClient.invalidateQueries({ queryKey: papersKey(projectId) });
    },
  });
}
