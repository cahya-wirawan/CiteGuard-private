import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Navigate, useLocation } from "react-router";

import { api, type User } from "@/lib/api";

export const meKey = ["auth", "me"] as const;
export const authConfigKey = ["auth", "config"] as const;

/** The logged-in user: undefined while loading, null when logged out. */
export function useCurrentUser() {
  return useQuery({ queryKey: meKey, queryFn: api.me, staleTime: 60_000 });
}

export function useAuthConfig() {
  return useQuery({ queryKey: authConfigKey, queryFn: api.authConfig, staleTime: Infinity });
}

/** Stores the user a login or registration returned, so no extra /me call is needed. */
export function useSetUser() {
  const queryClient = useQueryClient();
  return (user: User) => queryClient.setQueryData(meKey, user);
}

export function useLogout() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: api.logout,
    // Whatever the outcome, nothing of the old session stays on screen.
    onSettled: () => {
      queryClient.clear();
      queryClient.setQueryData(meKey, null);
    },
  });
}

export interface LoginState {
  from?: string;
}

/** Shows its children to a logged-in user and sends anyone else to /login. */
export function RequireAuth({ children }: { children: ReactNode }) {
  const location = useLocation();
  const { data: user, isPending, isError } = useCurrentUser();
  if (isPending) {
    return (
      <p role="status" className="p-8 text-sm text-muted-foreground">
        Loading…
      </p>
    );
  }
  if (isError || !user) {
    const state: LoginState = { from: location.pathname + location.search };
    return <Navigate to="/login" replace state={state} />;
  }
  return children;
}
