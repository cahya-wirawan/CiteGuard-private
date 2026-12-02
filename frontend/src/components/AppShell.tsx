import { LogOut } from "lucide-react";
import type { ReactNode } from "react";
import { Link, useNavigate } from "react-router";

import { useCurrentUser, useLogout } from "@/auth/session";
import { Button } from "@/components/ui/button";

/** Header and page frame for every logged-in view. */
export function AppShell({ children }: { children: ReactNode }) {
  const { data: user } = useCurrentUser();
  const logout = useLogout();
  const navigate = useNavigate();

  const logOut = () =>
    logout.mutate(undefined, { onSettled: () => navigate("/login", { replace: true }) });

  return (
    <div className="flex min-h-svh flex-col">
      <header className="border-b bg-card/60 backdrop-blur">
        <div className="mx-auto flex h-14 max-w-5xl items-center justify-between gap-4 px-6">
          <Link to="/projects" className="font-serif text-xl font-semibold tracking-tight">
            CiteGuard
          </Link>
          <div className="flex items-center gap-3 text-sm">
            {user && (
              <span className="hidden text-muted-foreground sm:inline">
                {user.display_name ?? user.email}
              </span>
            )}
            <Button variant="ghost" size="sm" onClick={logOut} disabled={logout.isPending}>
              <LogOut aria-hidden />
              Log out
            </Button>
          </div>
        </div>
      </header>
      <main className="mx-auto w-full max-w-5xl flex-1 px-6 py-10">{children}</main>
      <footer className="mx-auto w-full max-w-5xl px-6 py-6 text-xs text-muted-foreground">
        Version {__APP_VERSION__}
      </footer>
    </div>
  );
}
