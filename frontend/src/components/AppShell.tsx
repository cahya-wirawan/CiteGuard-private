import { LogOut } from "lucide-react";
import type { ReactNode } from "react";
import { Link, useNavigate } from "react-router";

import { useCurrentUser, useLogout } from "@/auth/session";
import { ThemeToggle } from "@/components/ThemeToggle";
import { Button } from "@/components/ui/button";

/** The document title of a page (React 19 hoists <title> into <head>). */
export function PageTitle({ title }: { title?: string }) {
  return <title>{title ? `${title} · CiteGuard` : "CiteGuard"}</title>;
}

/** Moves focus to the element with this id (a skip link's target, which has
 * tabIndex -1), so the next Tab continues from there. Returns whether it did. */
export function focusTarget(id: string): boolean {
  const target = document.getElementById(id);
  if (!target) return false;
  target.focus();
  target.scrollIntoView?.({ block: "nearest" });
  return true;
}

/** A link visible only when focused that moves focus to `target`: "Skip to the
 * content" is the first stop of every page's Tab order. */
export function SkipLink({
  target = "main",
  children = "Skip to the content",
}: {
  target?: string;
  children?: ReactNode;
}) {
  return (
    <a
      href={`#${target}`}
      onClick={(event) => {
        // The router would treat the hash as navigation; focus the target instead.
        if (focusTarget(target)) event.preventDefault();
      }}
      className="sr-only z-50 rounded-md bg-primary px-3 py-2 text-sm font-medium text-primary-foreground focus:not-sr-only focus:absolute focus:top-2 focus:left-2"
    >
      {children}
    </a>
  );
}

/** Header and page frame for every logged-in view. */
export function AppShell({ title, children }: { title?: string; children: ReactNode }) {
  const { data: user } = useCurrentUser();
  const logout = useLogout();
  const navigate = useNavigate();

  const logOut = () =>
    logout.mutate(undefined, { onSettled: () => navigate("/login", { replace: true }) });

  return (
    <div className="flex min-h-svh flex-col">
      <PageTitle title={title} />
      <SkipLink />
      <header className="border-b bg-card/60 backdrop-blur">
        <div className="mx-auto flex h-14 max-w-5xl items-center justify-between gap-4 px-6">
          <Link to="/projects" className="rounded-sm font-serif text-xl font-semibold tracking-tight">
            CiteGuard
          </Link>
          <div className="flex items-center gap-3 text-sm">
            <Link
              to="/about"
              className="rounded-sm text-muted-foreground underline-offset-4 hover:text-foreground hover:underline"
            >
              About
            </Link>
            <Link
              to="/benchmarks"
              className="rounded-sm text-muted-foreground underline-offset-4 hover:text-foreground hover:underline"
            >
              Benchmarks
            </Link>
            {user && (
              <span className="hidden text-muted-foreground sm:inline">
                {user.display_name ?? user.email}
              </span>
            )}
            <ThemeToggle />
            <Button variant="ghost" size="sm" onClick={logOut} disabled={logout.isPending}>
              <LogOut aria-hidden />
              Log out
            </Button>
          </div>
        </div>
      </header>
      <main id="main" tabIndex={-1} className="mx-auto w-full max-w-5xl flex-1 px-6 py-10 focus:outline-none">
        {children}
      </main>
      <footer className="mx-auto w-full max-w-5xl px-6 py-6 text-xs text-muted-foreground">
        Version {__APP_VERSION__}
      </footer>
    </div>
  );
}
