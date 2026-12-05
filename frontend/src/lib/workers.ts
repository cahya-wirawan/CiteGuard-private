/* Whether the workers are running (GET /workers). A paper or an audit waits in
   RabbitMQ until a worker takes it; without one (the stack started without
   `--profile workers`), a view would otherwise show it as being processed for
   ever. Asked only while something is queued, and again every few seconds, so
   the notice goes away once the worker starts. */

import { useQuery } from "@tanstack/react-query";

import { api } from "@/lib/api";

export const WORKERS_POLL_MS = 10_000;

export type Worker = "ingest" | "audit";

/** True when `active` work is queued for `worker` and no such worker is running.
 * Unknown (still loading, or RabbitMQ unreachable) counts as running: the views
 * then show what they showed before. */
export function useWaitingForWorker(
  worker: Worker,
  active: boolean,
  pollMs = WORKERS_POLL_MS,
): boolean {
  const workers = useQuery({
    queryKey: ["workers"],
    queryFn: () => api.workers(),
    enabled: active,
    refetchInterval: active ? pollMs : false,
    retry: false,
  });
  return active && workers.data?.[worker].running === false;
}
