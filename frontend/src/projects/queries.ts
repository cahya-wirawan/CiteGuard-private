import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, type Project } from "@/lib/api";

export const projectsKey = ["projects"] as const;

export function useProjects() {
  return useQuery({ queryKey: projectsKey, queryFn: api.listProjects });
}

export function useProject(id: string) {
  const queryClient = useQueryClient();
  return useQuery({
    queryKey: [...projectsKey, id],
    queryFn: () => api.getProject(id),
    // Shown at once when the list already holds it.
    initialData: () => queryClient.getQueryData<Project[]>(projectsKey)?.find((p) => p.id === id),
  });
}

export function useCreateProject() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: api.createProject,
    onSuccess: (project) => {
      // The list is oldest first, so the new project goes last.
      queryClient.setQueryData<Project[]>(projectsKey, (projects) =>
        projects ? [...projects, project] : projects,
      );
      void queryClient.invalidateQueries({ queryKey: projectsKey, exact: true });
    },
  });
}
