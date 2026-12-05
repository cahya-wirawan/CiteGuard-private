/* Says that queued work is waiting for a worker that is not running, and how to
   start it (see lib/workers.ts). */

import { PauseCircle } from "lucide-react";

import { Alert, AlertDescription } from "@/components/ui/alert";
import type { Worker } from "@/lib/workers";

const TEXT: Record<Worker, { title: string; body: string }> = {
  ingest: {
    title: "No ingest worker is running",
    body: "Uploaded papers wait in the queue and are indexed as soon as an ingest worker starts.",
  },
  audit: {
    title: "No audit worker is running",
    body: "Queued audits wait and start as soon as an audit worker starts.",
  },
};

export function WorkerNotice({ worker, className }: { worker: Worker; className?: string }) {
  const { title, body } = TEXT[worker];
  return (
    <Alert className={className} data-testid={`waiting-for-${worker}-worker`}>
      <PauseCircle aria-hidden />
      <AlertDescription>
        <p className="font-medium">{title}</p>
        <p className="text-muted-foreground">
          {body} In Docker Compose the workers start with{" "}
          <code className="font-mono text-xs">docker compose --profile workers up -d</code>.
        </p>
      </AlertDescription>
    </Alert>
  );
}
