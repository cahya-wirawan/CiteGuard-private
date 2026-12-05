/* A project's audit runs and thesis files (W3-03): server state for the project
   page. The run list is fetched again every few seconds while a run is queued or
   running, so its status moves on without a reload. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, ApiError, type AuditRunListItem, type AuditStart } from "@/lib/api";

export const auditsKey = (projectId: string) => ["audits", projectId] as const;
export const filesKey = (projectId: string) => ["project-files", projectId] as const;

export const RUNS_POLL_MS = 5000;

export const active = (run: AuditRunListItem) => run.status === "QUEUED" || run.status === "RUNNING";

export function useAudits(projectId: string, pollMs = RUNS_POLL_MS) {
  return useQuery({
    queryKey: auditsKey(projectId),
    queryFn: () => api.listAudits(projectId),
    refetchInterval: (query) => (query.state.data?.some(active) ? pollMs : false),
  });
}

export function useProjectFiles(projectId: string) {
  return useQuery({
    queryKey: filesKey(projectId),
    queryFn: () => api.listFiles(projectId),
    // 503 projects_unavailable is how the API is configured, not a passing failure.
    retry: (failures, error) => !(error instanceof ApiError) && failures < 2,
  });
}

export function useStartAudit(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (start: AuditStart) => api.startAudit(projectId, start),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: auditsKey(projectId) }),
  });
}
