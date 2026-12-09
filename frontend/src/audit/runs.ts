/* A project's audit runs and thesis files (W3-03): server state for the project
   page. The run list is fetched again every few seconds while a run is queued or
   running, so its status moves on without a reload. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  api,
  ApiError,
  type AuditRunListItem,
  type AuditStart,
  type ProjectFile,
  type ThesisUpload,
  type UploadedFiles,
  type UploadedProject,
} from "@/lib/api";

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

/** Uploads a chapter (and its .bib). The new files are put at the top of the
 * cached listing at once, as the API lists them, so they can be chosen before the
 * listing is fetched again. */
export function useUploadThesisFiles(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (upload: ThesisUpload) => api.uploadThesisFiles(projectId, upload),
    onSuccess: (uploaded: UploadedFiles) => {
      const added = [uploaded.chapter, ...(uploaded.bibliography ? [uploaded.bibliography] : [])];
      queryClient.setQueryData<{ items: ProjectFile[]; truncated: boolean }>(
        filesKey(projectId),
        (listing) => ({
          items: [...added, ...(listing?.items ?? [])],
          truncated: listing?.truncated ?? false,
        }),
      );
      void queryClient.invalidateQueries({ queryKey: filesKey(projectId) });
    },
  });
}

/** Uploads a LaTeX project (.zip) and puts its files at the top of the cached
 * listing at once, as the listing will show them. */
export function useUploadThesisProject(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (archive: File) => api.uploadThesisProject(projectId, archive),
    onSuccess: (uploaded: UploadedProject) => {
      queryClient.setQueryData<{ items: ProjectFile[]; truncated: boolean }>(
        filesKey(projectId),
        (listing) => ({
          items: [...uploaded.items, ...(listing?.items ?? [])],
          truncated: listing?.truncated ?? false,
        }),
      );
      void queryClient.invalidateQueries({ queryKey: filesKey(projectId) });
    },
  });
}

/** Deletes an uploaded file and drops it from the cached listing at once. */
export function useDeleteThesisFile(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (path: string) => api.deleteThesisFile(projectId, path),
    onSuccess: (_: void, path: string) => {
      queryClient.setQueryData<{ items: ProjectFile[]; truncated: boolean }>(
        filesKey(projectId),
        (listing) => listing && { ...listing, items: listing.items.filter((file) => file.path !== path) },
      );
      void queryClient.invalidateQueries({ queryKey: filesKey(projectId) });
    },
  });
}

export function useStartAudit(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (start: AuditStart) => api.startAudit(projectId, start),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: auditsKey(projectId) }),
  });
}
