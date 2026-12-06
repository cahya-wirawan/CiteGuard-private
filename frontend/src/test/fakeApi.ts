import { vi } from "vitest";

import type { AuthConfig, Paper, PaperImport, Project, User, Workers } from "@/lib/api";

/** A fake of the backend's /api/v1 routes, installed as `fetch`. It answers with
 * the same status codes and problem documents as the real API (TDD §7.1, §8). */

export const DEMO: User = {
  id: "0190a3c4-0000-7000-8000-000000000001",
  email: "researcher@citeguard.local",
  display_name: "Demo Researcher",
  auth_provider: "dev_local",
};

export const PASSWORD = "citeguard-demo";

type Handler = (body: unknown) => Response | Promise<Response>;

const sha256Of = (n: number) => n.toString(16).padStart(64, "0");

export function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

export function problem(status: number, code: string, detail?: string, extra = {}): Response {
  return new Response(JSON.stringify({ type: "about:blank", status, code, detail, ...extra }), {
    status,
    headers: { "content-type": "application/problem+json" },
  });
}

export interface FakeApi {
  calls: string[];
  projects: Project[];
  /** "valid", "expired" (next call answers access_token_expired) or "none". */
  session: "valid" | "expired" | "none";
  refreshWorks: boolean;
  config: AuthConfig;
  /** Each project's papers, by project ID; uploads add to it as PENDING. */
  papers: Record<string, Paper[]>;
  /** GET /workers: both running unless a test stops one. */
  workers: Workers;
  /** Moves a paper on, as the ingest worker would. */
  ingest: (citeKey: string, change: Partial<Paper>) => void;
  /** Overrides one route, as "METHOD /path". */
  on: (route: string, handler: Handler) => void;
}

export function installFakeApi(options: Partial<Pick<FakeApi, "session" | "projects">> = {}) {
  const overrides = new Map<string, Handler>();
  const api: FakeApi = {
    calls: [],
    projects: options.projects ?? [],
    session: options.session ?? "none",
    refreshWorks: true,
    config: { auth_mode: "dev", login_url: "/api/v1/auth/dev/login" },
    papers: {},
    workers: { ingest: { running: true }, audit: { running: true } },
    ingest: (citeKey, change) => {
      for (const papers of Object.values(api.papers)) {
        const index = papers.findIndex((paper) => paper.cite_key === citeKey);
        const paper = papers[index];
        if (paper) papers[index] = { ...paper, ...change };
      }
    },
    on: (route, handler) => overrides.set(route, handler),
  };

  const papersRoute = (projectId: string, method: string): Handler => (body) =>
    authenticated(() => {
      if (!api.projects.some((p) => p.id === projectId)) {
        return problem(404, "project_not_found", "Project not found.");
      }
      const papers = (api.papers[projectId] ??= []);
      if (method === "GET") {
        const items = [...papers].sort((a, b) => (a.cite_key < b.cite_key ? -1 : 1));
        return json(200, { items });
      }
      const form = body as FormData;
      const file = form.get("file") as File;
      const citeKey = String(form.get("cite_key"));
      if (file.type !== "application/pdf") {
        return problem(415, "unsupported_media_type", "The file must be sent as application/pdf.");
      }
      if (papers.some((paper) => paper.cite_key === citeKey)) {
        return problem(409, "duplicate_cite_key", `The project already has a paper with cite key '${citeKey}'.`);
      }
      const year = form.get("year");
      const paper: Paper = {
        id: `0190a3c4-0000-7000-9000-${String(papers.length + 1).padStart(12, "0")}`,
        cite_key: citeKey,
        title: (form.get("title") as string | null) || null,
        pub_year: year ? Number(year) : null,
        doi: (form.get("doi") as string | null) || null,
        doc_sha256: sha256Of(papers.length + 1),
        source_url: null,
        ingest_status: "PENDING",
        page_count: null,
        chunk_count: 0,
        ingest_error: null,
        graph_status: "PENDING",
        graph_error: null,
        created_at: new Date().toISOString(),
      };
      papers.push(paper);
      return json(201, paper);
    });

  /** POST /projects/{id}/papers/import: PENDING papers without a PDF yet. */
  const importRoute = (projectId: string): Handler => (body) =>
    authenticated(() => {
      if (!api.projects.some((p) => p.id === projectId)) {
        return problem(404, "project_not_found", "Project not found.");
      }
      const papers = (api.papers[projectId] ??= []);
      const items = (body as { papers: PaperImport[] }).papers;
      const taken = items.find((item) => papers.some((paper) => paper.cite_key === item.cite_key));
      if (taken) {
        return problem(409, "duplicate_cite_key", `The project already has a paper with cite key '${taken.cite_key}'.`);
      }
      const created = items.map((item, index): Paper => ({
        id: `0190a3c4-0000-7000-9100-${String(papers.length + index + 1).padStart(12, "0")}`,
        cite_key: item.cite_key,
        title: item.title ?? null,
        pub_year: item.year ?? null,
        doi: item.doi ?? null,
        doc_sha256: null,
        source_url: item.pdf_url,
        ingest_status: "PENDING",
        page_count: null,
        chunk_count: 0,
        ingest_error: null,
        graph_status: "PENDING",
        graph_error: null,
        created_at: new Date().toISOString(),
      }));
      papers.push(...created);
      return json(201, { items: created });
    });

  const authenticated = (handler: () => Response): Response => {
    if (api.session === "none") return problem(401, "not_authenticated", "Log in to continue.");
    if (api.session === "expired") {
      return problem(401, "access_token_expired", "The access token has expired.");
    }
    return handler();
  };

  const routes: Record<string, Handler> = {
    "GET /api/v1/auth/config": () => json(200, api.config),
    "GET /api/v1/auth/me": () => authenticated(() => json(200, DEMO)),
    "POST /api/v1/auth/dev/login": (body) => {
      const { email, password } = body as { email: string; password: string };
      if (email.trim().toLowerCase() !== DEMO.email || password !== PASSWORD) {
        return problem(401, "invalid_credentials", "The email or password is wrong.");
      }
      api.session = "valid";
      return json(200, DEMO);
    },
    "POST /api/v1/auth/dev/register": (body) => {
      const { email } = body as { email: string };
      if (email === DEMO.email) {
        return problem(409, "duplicate_email", "This email is already registered.");
      }
      api.session = "valid";
      return json(201, { ...DEMO, email, display_name: null });
    },
    "POST /api/v1/auth/refresh": () => {
      if (!api.refreshWorks) return problem(401, "not_authenticated", "Log in to continue.");
      api.session = "valid";
      return new Response(null, { status: 204 });
    },
    "POST /api/v1/auth/logout": () => {
      api.session = "none";
      return new Response(null, { status: 204 });
    },
    "GET /api/v1/workers": () => authenticated(() => json(200, api.workers)),
    "GET /api/v1/projects": () => authenticated(() => json(200, { items: api.projects })),
    "POST /api/v1/projects": (body) =>
      authenticated(() => {
        const title = (body as { title: string }).title.trim();
        if (!title) {
          return problem(422, "validation_failed", "The request is invalid.", {
            errors: [{ loc: ["body", "title"], msg: "String should have at least 1 character", type: "string_too_short" }],
          });
        }
        const project: Project = {
          id: `0190a3c4-0000-7000-8000-${String(api.projects.length + 100).padStart(12, "0")}`,
          title,
          created_at: "2026-12-03T10:00:00Z",
        };
        api.projects.push(project);
        return json(201, project);
      }),
  };

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://localhost");
    const route = `${init?.method ?? "GET"} ${url.pathname}`;
    api.calls.push(route);
    const body = typeof init?.body === "string" ? (JSON.parse(init.body) as unknown) : init?.body;
    const projectMatch = url.pathname.match(/^\/api\/v1\/projects\/([^/]+)$/);
    const papersMatch = url.pathname.match(/^\/api\/v1\/projects\/([^/]+)\/papers$/);
    const importMatch = url.pathname.match(/^\/api\/v1\/projects\/([^/]+)\/papers\/import$/);
    const method = init?.method ?? "GET";
    const handler =
      overrides.get(route) ??
      routes[route] ??
      (papersMatch && (method === "GET" || method === "POST")
        ? papersRoute(papersMatch[1] ?? "", method)
        : undefined) ??
      (importMatch && method === "POST" ? importRoute(importMatch[1] ?? "") : undefined) ??
      (projectMatch && (init?.method ?? "GET") === "GET"
        ? () =>
            authenticated(() => {
              const project = api.projects.find((p) => p.id === projectMatch[1]);
              return project
                ? json(200, project)
                : problem(404, "project_not_found", "Project not found.");
            })
        : undefined);
    if (!handler) return problem(404, "not_found", `No fake route for ${route}`);
    return handler(body);
  });
  vi.stubGlobal("fetch", fetchMock);
  return api;
}
