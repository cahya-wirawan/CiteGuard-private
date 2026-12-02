import { BookOpen, ChevronRight, Plus } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link } from "react-router";

import { AppShell } from "@/components/AppShell";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { describeError, type Project } from "@/lib/api";
import { FormError } from "@/pages/LoginPage";
import { useCreateProject, useProjects } from "@/projects/queries";

const MAX_TITLE = 200;

const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });

export function ProjectsPage() {
  const projects = useProjects();

  return (
    <AppShell>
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
          {projects.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
          {projects.isError && <FormError message={describeError(projects.error)} />}
          {projects.data?.length === 0 && (
            <div className="rounded-xl border border-dashed px-6 py-12 text-center">
              <BookOpen className="mx-auto size-6 text-muted-foreground" aria-hidden />
              <p className="mt-3 font-medium">No projects yet</p>
              <p className="mt-1 text-sm text-muted-foreground">
                Create one for your thesis to start auditing chapters.
              </p>
            </div>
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
        className="flex items-center justify-between gap-4 px-5 py-4 transition-colors hover:bg-accent/60 focus-visible:bg-accent/60 focus-visible:outline-none"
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

function NewProjectForm() {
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
    create.mutate(title.trim(), { onSuccess: () => setTitle("") });
  };

  const error = empty ? "Give the project a title." : create.error && describeError(create.error);

  return (
    <Card className="h-fit">
      <CardHeader>
        <CardTitle>
          <h2>New project</h2>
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
