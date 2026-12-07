/* The welcome page (W4-09): how CiteGuard is used, shown once to a user who logs in
   without any project yet, and linked from the empty project list afterwards. It
   ends with the form for the first project, which opens that project's page, where
   the getting-started list (src/projects/GettingStarted.tsx) takes over.

   "Seen" is kept per user in this browser: a user without projects who logs in on
   another browser sees it once more there. Nothing is stored on the server. */

import { useEffect } from "react";
import { Link, useNavigate } from "react-router";

import { useCurrentUser } from "@/auth/session";
import { AppShell } from "@/components/AppShell";
import { Walkthrough } from "@/onboarding/Walkthrough";
import { markWelcomeSeen } from "@/onboarding/welcome";
import { NewProjectForm } from "@/pages/ProjectsPage";

export function WelcomePage() {
  const { data: user } = useCurrentUser();
  const navigate = useNavigate();

  useEffect(() => {
    if (user) markWelcomeSeen(user.id);
  }, [user]);

  return (
    <AppShell title="Welcome">
      <h1 className="font-serif text-3xl font-semibold tracking-tight">Welcome to CiteGuard</h1>
      <p className="mt-2 max-w-prose text-muted-foreground">
        Four steps take a chapter from upload to a reviewed audit. Each project’s page lists them
        again and ticks them off as you go.
      </p>
      <div className="mt-10">
        <Walkthrough />
      </div>
      <div className="mt-12 grid gap-8 border-t pt-8 md:grid-cols-[minmax(0,1fr)_20rem]">
        <div>
          <h2 className="font-serif text-2xl font-medium tracking-tight">Start with a project</h2>
          <p className="mt-2 max-w-prose text-muted-foreground">
            One project per thesis: its chapters, the papers they cite and their audits. The
            chapters of one thesis belong in the same project, so that their papers are shared.
          </p>
          <Link
            to="/projects"
            className="mt-4 inline-block rounded-sm text-sm text-muted-foreground underline underline-offset-4 hover:text-foreground"
          >
            Go to your projects
          </Link>
        </div>
        <NewProjectForm
          title="Your first project"
          onCreated={(project) => void navigate(`/projects/${project.id}`)}
        />
      </div>
    </AppShell>
  );
}
