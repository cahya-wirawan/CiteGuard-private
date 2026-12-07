import { BookOpen, ChevronRight, Plus } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link, Navigate } from "react-router";

import { useCurrentUser } from "@/auth/session";
import { AppShell } from "@/components/AppShell";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { describeError, type Project } from "@/lib/api";
import { hasSeenWelcome } from "@/onboarding/welcome";
import { FormError } from "@/pages/LoginPage";
import { useCreateProject, useProjects } from "@/projects/queries";

const MAX_TITLE = 200;

const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });

export function ProjectsPage() {
  const projects = useProjects();
  const { data: user } = useCurrentUser();

  // A user's first visit without any project starts with the welcome page.
  if (user && projects.data?.length === 0 && !hasSeenWelcome(user.id)) {
    return <Navigate to="/welcome" replace />;
  }

  return (
    <AppShell title="Projects">
      <div className="grid gap-10 md:grid-cols-[1fr_20rem]">
        <section aria-labelledby="projects-heading" className="grid content-start gap-4">
          <div>
            <h1 id="projects-heading" className="font-serif text-3xl font-semibold tracking-tight">
              Projects
            </h1>
            <p className="mt-1 text-sm text-muted-foreground">
              One project per thesis: its chapters, its bibliography and its audits.
            </p>
          </div>
          {projects.isPending && <LoadingState label="Loading your projects…" />}
          {projects.isError && (
            <ErrorState error={projects.error} onRetry={() => void projects.refetch()} />
          )}
          {projects.data?.length === 0 && (
            <EmptyState icon={BookOpen} title="No projects yet">
              Create one for your thesis to start auditing chapters.{" "}
              <Link to="/welcome" className="rounded-sm underline underline-offset-4 hover:text-foreground">
                See how CiteGuard is used
              </Link>
              .
            </EmptyState>
          )}
          {projects.data && projects.data.length > 0 && (
            <ul className="divide-y overflow-hidden rounded-xl border bg-card">
              {projects.data.map((project) => (
                <ProjectRow key={project.id} project={project} />
              ))}
            </ul>
          )}
        </section>
        <NewProjectForm />
      </div>
    </AppShell>
  );
}

function ProjectRow({ project }: { project: Project }) {
  return (
    <li>
      <Link
        to={`/projects/${project.id}`}
        className="flex items-center justify-between gap-4 px-5 py-4 transition-colors hover:bg-accent/60 focus-visible:bg-accent/60 focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring focus-visible:ring-inset"
      >
        <span className="min-w-0">
          <span className="block truncate font-medium">{project.title}</span>
          <span className="text-xs text-muted-foreground">
            Created <time dateTime={project.created_at}>{dateFormat.format(new Date(project.created_at))}</time>
          </span>
        </span>
        <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />
      </Link>
    </li>
  );
}

export function NewProjectForm({
  title: heading = "New project",
  onCreated,
}: {
  title?: string;
  onCreated?: (project: Project) => void;
} = {}) {
  const [title, setTitle] = useState("");
  const [empty, setEmpty] = useState(false);
  const create = useCreateProject();

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!title.trim()) {
      setEmpty(true);
      return;
    }
    setEmpty(false);
    create.mutate(title.trim(), {
      onSuccess: (project) => {
        setTitle("");
        onCreated?.(project);
      },
    });
  };

  const error = empty ? "Give the project a title." : create.error && describeError(create.error);

  return (
    <Card className="h-fit">
      <CardHeader>
        <CardTitle>
          <h2>{heading}</h2>
        </CardTitle>
        <CardDescription>Usually the working title of your thesis.</CardDescription>
      </CardHeader>
      <CardContent>
        <form className="grid gap-4" onSubmit={submit} noValidate>
          <FormError message={error || null} />
          <div className="grid gap-2">
            <Label htmlFor="project-title">Title</Label>
            <Input
              id="project-title"
              maxLength={MAX_TITLE}
              aria-invalid={empty || undefined}
              value={title}
              onChange={(event) => setTitle(event.target.value)}
            />
          </div>
          <Button type="submit" disabled={create.isPending}>
            <Plus aria-hidden />
            {create.isPending ? "Creating…" : "Create project"}
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}
