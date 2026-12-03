/* A run's progress events, live (W3-03): `GET /api/v1/audits/{run_id}/stream`
   (TDD §7.1) through the browser's EventSource.

   The stream replays the run's stored events, then sends live ones, and ends
   after RUN_COMPLETED or RUN_FAILED; events are kept in seq order and a seq
   already seen is dropped. A dropped connection is reopened by the browser,
   which sends Last-Event-ID. When the server refuses the connection instead (the
   access token expired, or the run ended and the client already has every event,
   204), EventSource gives up: the hook then asks the API who is logged in (which
   refreshes an expired session, src/lib/api.ts) and opens a new EventSource with
   `?after=<last seq>`, at most a few times.

   The report stays server state under `auditReportKey(runId)`. The claims it
   lists are stored by the worker before their events are sent, so the report is
   fetched again after a verdict, a patch or the end of the run, at most once per
   `refetchDelayMs`. */

import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";

import { EVENT_TYPES, isTerminal, type ProgressEvent } from "@/audit/events";
import { auditReportKey } from "@/audit/review";
import { API_BASE, api } from "@/lib/api";

export type StreamState = "connecting" | "live" | "reconnecting" | "ended" | "lost";

export interface AuditStream {
  events: ProgressEvent[];
  state: StreamState;
  /** Opens the stream again after it was lost, resuming after the last event. */
  retry: () => void;
}

/** The events that change the report. */
const REPORTED = new Set<ProgressEvent["type"]>([
  "VERDICT_READY",
  "PATCH_READY",
  "RUN_COMPLETED",
  "RUN_FAILED",
]);

const MAX_REOPENS = 4;

export function streamUrl(runId: string, after: number): string {
  const base = `${API_BASE}/audits/${encodeURIComponent(runId)}/stream`;
  return after >= 0 ? `${base}?after=${after}` : base;
}

export function useAuditStream(
  runId: string,
  { enabled = true, refetchDelayMs = 300 }: { enabled?: boolean; refetchDelayMs?: number } = {},
): AuditStream {
  const queryClient = useQueryClient();
  const [events, setEvents] = useState<ProgressEvent[]>([]);
  const [state, setState] = useState<StreamState>("connecting");
  const lastSeq = useRef(-1);
  // Bumped by retry(), which runs the effect again with the same last event.
  const [attempt, setAttempt] = useState(0);
  const retry = useCallback(() => {
    setState("connecting");
    setAttempt((value) => value + 1);
  }, []);

  useEffect(() => {
    if (!enabled) return;
    let source: EventSource | null = null;
    let closed = false;
    let ended = false;
    let reopens = 0;
    let refetch: ReturnType<typeof setTimeout> | null = null;
    let reopen: ReturnType<typeof setTimeout> | null = null;

    const refreshReport = () => {
      refetch ??= setTimeout(() => {
        refetch = null;
        void queryClient.invalidateQueries({ queryKey: auditReportKey(runId) });
      }, refetchDelayMs);
    };

    const receive = (message: MessageEvent<string>) => {
      let event: ProgressEvent;
      try {
        event = JSON.parse(message.data) as ProgressEvent;
      } catch {
        return;
      }
      if (event.seq <= lastSeq.current) return;
      lastSeq.current = event.seq;
      reopens = 0;
      setEvents((previous) => [...previous, event]);
      if (REPORTED.has(event.type)) refreshReport();
      if (isTerminal(event)) {
        ended = true;
        source?.close();
        setState("ended");
      }
    };

    const open = () => {
      if (closed) return;
      const current = new EventSource(streamUrl(runId, lastSeq.current));
      source = current;
      for (const type of EVENT_TYPES) current.addEventListener(type, receive);
      current.onopen = () => setState("live");
      current.onerror = () => {
        if (ended || closed) return;
        if (current.readyState !== EventSource.CLOSED) {
          setState("reconnecting"); // the browser reopens it with Last-Event-ID
          return;
        }
        current.close();
        void giveUpOrReopen();
      };
    };

    const giveUpOrReopen = async () => {
      // A refused connection: a 204 (the run ended and nothing is missing), an
      // expired session, or the API being away. The report tells the first apart.
      refreshReport();
      const report = await api.auditReport(runId).catch(() => null);
      if (closed) return;
      if (report && (report.status === "COMPLETED" || report.status === "FAILED")) {
        ended = true;
        setState("ended");
        return;
      }
      if (reopens >= MAX_REOPENS) {
        setState("lost");
        return;
      }
      reopens += 1;
      setState("reconnecting");
      // Refreshes an expired access token before the new EventSource asks.
      await api.me().catch(() => null);
      reopen = setTimeout(open, 500 * 2 ** (reopens - 1));
    };

    open();
    return () => {
      closed = true;
      source?.close();
      if (refetch) clearTimeout(refetch);
      if (reopen) clearTimeout(reopen);
    };
  }, [runId, enabled, refetchDelayMs, queryClient, attempt]);

  return { events, state, retry };
}
