/**
 * The API client (TDD §7.1, §8). The API is served from the same origin under
 * /api/v1: the Vite dev server and nginx both forward /api to backend-api, so the
 * session cookies are first-party and no CORS request is made.
 *
 * Errors are RFC 9457 problem documents; `ApiError.code` is the stable name to
 * switch on. An expired access token (401 `access_token_expired`) triggers one
 * POST /auth/refresh, shared by every request that hit it at the same time, and the
 * request is retried once.
 */

import type { ClaimLineage, ExplorerRelation, ProjectGraph } from "@/audit/graph";
import type {
  AblationProfile,
  AuditReport,
  AuditRunStatus,
  ReportPatch,
  ReviewState,
} from "@/audit/report";

export const API_BASE = "/api/v1";

export interface FieldError {
  loc: (string | number)[];
  msg: string;
  type: string;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly detail: string | undefined;
  readonly errors: FieldError[];

  constructor(status: number, code: string, detail?: string, errors: FieldError[] = []) {
    super(detail ?? code);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.detail = detail;
    this.errors = errors;
  }
}

/** Raised when the request never got an HTTP answer (offline, API down). */
export class NetworkError extends Error {
  constructor() {
    super("The CiteGuard API could not be reached.");
    this.name = "NetworkError";
  }
}

export interface User {
  id: string;
  email: string;
  display_name: string | null;
  auth_provider: "dev_local" | "google";
}

export interface AuthConfig {
  auth_mode: "dev" | "prod";
  login_url: string;
}

export interface Project {
  id: string;
  title: string;
  created_at: string;
}

/** papers.ingest_status (TDD §5.0): PENDING until the paper's chunks are stored. */
export type IngestStatus = "PENDING" | "INDEXED" | "FAILED";

/** papers.graph_status (TDD §5.0): the knowledge graph, built after the paper is
 * INDEXED. A paper is searchable while its graph is PENDING or after it FAILED. */
export type GraphStatus = "PENDING" | "READY" | "FAILED";

/** A reference paper as GET /projects/{id}/papers lists it. */
/** GET /workers: whether a worker consumes each command queue. */
export interface Workers {
  ingest: { running: boolean };
  audit: { running: boolean };
}

export interface Paper {
  id: string;
  cite_key: string;
  title: string | null;
  pub_year: number | null;
  doi: string | null;
  /** Null until the ingest worker has downloaded a paper added from the bibliography. */
  doc_sha256: string | null;
  /** Where such a paper is downloaded from; null for an uploaded PDF. */
  source_url: string | null;
  ingest_status: IngestStatus;
  /** The PDF's pages, once INDEXED. */
  page_count: number | null;
  chunk_count: number;
  /** Why the paper could not be ingested, once FAILED. */
  ingest_error: string | null;
  graph_status: GraphStatus;
  /** Why the knowledge graph could not be built, once its status is FAILED. */
  graph_error: string | null;
  created_at: string;
}

/** A run as POST /projects/{id}/audits answers it (202). */
export interface AuditRun {
  id: string;
  project_id: string;
  status: AuditRunStatus;
  file_path: string;
  section_heading: string | null;
  bib_path: string | null;
  ablation_profile: AblationProfile;
  created_at: string;
}

/** A run in GET /projects/{id}/audits, newest first. */
export interface AuditRunListItem extends AuditRun {
  started_at: string | null;
  completed_at: string | null;
  /** Once COMPLETED. */
  claims_total: number | null;
  /** Once FAILED. */
  error: string | null;
}

export interface AuditStart {
  filePath: string;
  sectionHeading?: string;
  bibPath?: string;
}

/** A .tex, .md or .bib file of the project (GET /projects/{id}/files): in the
 * project directory, or uploaded, with a path under `uploads/`. */
export interface ProjectFile {
  path: string;
  size: number;
}

/** One key a chapter cites, from POST /projects/{id}/papers/discover (W4-01). */
export interface DiscoveredEntry {
  cite_key: string;
  /** The .bib has an entry for the key. */
  in_bib: boolean;
  title: string | null;
  authors: string[];
  year: number | null;
  doi: string | null;
  arxiv_id: string | null;
  /** The corpus already has a paper with this key. */
  in_corpus: boolean;
}

/** What POST /projects/{id}/papers/lookup found for one entry. `match` says how
 * sure it is: an arXiv ID or DOI, or only an identical title. */
export interface PaperLookup {
  found: boolean;
  match: "arxiv" | "doi" | "title" | null;
  title: string | null;
  authors: string[];
  year: number | null;
  doi: string | null;
  arxiv_id: string | null;
  pdf_url: string | null;
  pdf_source: "arxiv" | "open_access" | null;
}

/** A paper approved for POST /projects/{id}/papers/import; the ingest worker
 * downloads its PDF from `pdf_url`. */
export interface PaperImport {
  cite_key: string;
  pdf_url: string;
  title?: string;
  year?: number;
  doi?: string;
}

/** A chapter and optionally its .bib, as files chosen or text pasted. */
export interface ThesisUpload {
  chapter: File;
  bibliography?: File;
}

/** The stored upload (POST /projects/{id}/files): the paths to audit. */
export interface UploadedFiles {
  chapter: ProjectFile;
  bibliography: ProjectFile | null;
}

/** A text file of an uploaded project that was not kept, and why. */
export interface SkippedFile {
  path: string;
  reason:
    | "not_utf8"
    | "empty"
    | "too_large"
    | "duplicate"
    | "unsafe_path"
    | "symlink"
    | "encrypted"
    | "unsupported_compression";
}

/** A LaTeX project stored from a .zip (POST /projects/{id}/files/archive): its
 * kept .tex, .md and .bib files in listing order, the text files left out, and
 * how many other entries (figures, classes, folders) the archive had. */
export interface UploadedProject {
  items: ProjectFile[];
  skipped: SkippedFile[];
  ignored: number;
}

/** A file's text exactly as stored (GET /projects/{id}/files/source). */
export interface FileSource {
  path: string;
  content: string;
  sha256: string;
}

export interface PaperUpload {
  file: File;
  citeKey: string;
  title?: string;
  year?: number;
  doi?: string;
}

interface Problem {
  code?: unknown;
  detail?: unknown;
  errors?: unknown;
}

async function toApiError(response: Response): Promise<ApiError> {
  let problem: Problem = {};
  try {
    problem = (await response.json()) as Problem;
  } catch {
    // Not JSON, for example an HTML error page from a proxy.
  }
  return new ApiError(
    response.status,
    typeof problem.code === "string" ? problem.code : `http_${response.status}`,
    typeof problem.detail === "string" ? problem.detail : undefined,
    Array.isArray(problem.errors) ? (problem.errors as FieldError[]) : [],
  );
}

async function send(path: string, init: RequestInit): Promise<Response> {
  const headers = new Headers(init.headers);
  headers.set("Accept", "application/json, application/problem+json");
  // A FormData body gets its multipart Content-Type, with the boundary, from fetch.
  if (typeof init.body === "string") headers.set("Content-Type", "application/json");
  try {
    return await fetch(`${API_BASE}${path}`, { ...init, headers, credentials: "same-origin" });
  } catch {
    throw new NetworkError();
  }
}

let refreshing: Promise<boolean> | null = null;

/** POST /auth/refresh once for everyone waiting; true when a new session was issued. */
function refreshSession(): Promise<boolean> {
  refreshing ??= send("/auth/refresh", { method: "POST" })
    .then((response) => response.ok)
    .catch(() => false)
    .finally(() => {
      refreshing = null;
    });
  return refreshing;
}

export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response = await send(path, init);
  if (response.status === 401) {
    const error = await toApiError(response.clone());
    if (error.code === "access_token_expired") {
      if (!(await refreshSession())) {
        throw new ApiError(401, "not_authenticated", "Your session has ended. Log in again.");
      }
      response = await send(path, init);
    }
  }
  if (!response.ok) throw await toApiError(response);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

const json = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

export const api = {
  authConfig: () => request<AuthConfig>("/auth/config"),

  /** The logged-in user, or null when there is no valid session. */
  me: async (): Promise<User | null> => {
    try {
      return await request<User>("/auth/me");
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) return null;
      throw error;
    }
  },

  /** Dev mode only. `loginUrl` comes from GET /auth/config. */
  login: (loginUrl: string, email: string, password: string) =>
    request<User>(loginUrl.replace(API_BASE, ""), json({ email, password })),

  register: (email: string, password: string, displayName?: string) =>
    request<User>(
      "/auth/dev/register",
      json({ email, password, display_name: displayName || undefined }),
    ),

  logout: () => request<void>("/auth/logout", { method: "POST" }),

  listProjects: async (): Promise<Project[]> =>
    (await request<{ items: Project[] }>("/projects")).items,

  getProject: (id: string) => request<Project>(`/projects/${encodeURIComponent(id)}`),

  createProject: (title: string) => request<Project>("/projects", json({ title })),

  listPapers: async (projectId: string): Promise<Paper[]> =>
    (await request<{ items: Paper[] }>(`/projects/${encodeURIComponent(projectId)}/papers`))
      .items,

  /** Uploads a reference PDF for one cite key of the thesis's .bib (multipart form). */
  uploadPaper: (projectId: string, upload: PaperUpload) => {
    const form = new FormData();
    // Some systems give a PDF no media type; the API wants application/pdf and checks
    // the %PDF- header itself.
    const file =
      upload.file.type === ""
        ? new File([upload.file], upload.file.name, { type: "application/pdf" })
        : upload.file;
    form.set("file", file, file.name);
    form.set("cite_key", upload.citeKey);
    if (upload.title) form.set("title", upload.title);
    if (upload.year !== undefined) form.set("year", String(upload.year));
    if (upload.doi) form.set("doi", upload.doi);
    return request<Paper>(`/projects/${encodeURIComponent(projectId)}/papers`, {
      method: "POST",
      body: form,
    });
  },

  /** The keys a chapter cites, in order of first citation, with their .bib entries. */
  discoverPapers: async (projectId: string, filePath: string, bibPath?: string) =>
    (
      await request<{ entries: DiscoveredEntry[] }>(
        `/projects/${encodeURIComponent(projectId)}/papers/discover`,
        json({ file_path: filePath, bib_path: bibPath || undefined }),
      )
    ).entries,

  /** Looks one cited paper up by arXiv ID, DOI or title. */
  lookupPaper: (projectId: string, query: { doi?: string; arxivId?: string; title?: string }) =>
    request<PaperLookup>(
      `/projects/${encodeURIComponent(projectId)}/papers/lookup`,
      json({ doi: query.doi, arxiv_id: query.arxivId, title: query.title }),
    ),

  /** Adds approved papers; the ingest worker downloads each PDF (all or nothing). */
  importPapers: async (projectId: string, papers: PaperImport[]): Promise<Paper[]> =>
    (
      await request<{ items: Paper[] }>(
        `/projects/${encodeURIComponent(projectId)}/papers/import`,
        json({ papers }),
      )
    ).items,

  /** The project's .tex, .md and .bib files; 503 projects_unavailable when the API
   * cannot read the project directory. */
  listFiles: async (projectId: string): Promise<{ items: ProjectFile[]; truncated: boolean }> =>
    request(`/projects/${encodeURIComponent(projectId)}/files`),

  /** Stores a chapter, and optionally its .bib, as a new upload (multipart form);
   * 503 uploads_unavailable when the server keeps no uploads. */
  uploadThesisFiles: (projectId: string, upload: ThesisUpload) => {
    const form = new FormData();
    form.set("chapter", upload.chapter, upload.chapter.name);
    if (upload.bibliography) form.set("bibliography", upload.bibliography, upload.bibliography.name);
    return request<UploadedFiles>(`/projects/${encodeURIComponent(projectId)}/files`, {
      method: "POST",
      body: form,
    });
  },

  /** Stores a whole LaTeX project, sent as a .zip, as one new upload; only its
   * .tex, .md and .bib files are kept, with their folders. */
  uploadThesisProject: (projectId: string, archive: File) => {
    const form = new FormData();
    form.set("archive", archive, archive.name);
    return request<UploadedProject>(`/projects/${encodeURIComponent(projectId)}/files/archive`, {
      method: "POST",
      body: form,
    });
  },

  /** Deletes one uploaded file (a path under uploads/); 409 file_in_use while a
   * queued or running audit reads it. */
  deleteThesisFile: (projectId: string, path: string) =>
    request<void>(
      `/projects/${encodeURIComponent(projectId)}/files?${new URLSearchParams({ path }).toString()}`,
      { method: "DELETE" },
    ),

  /** A chapter's text, for the thesis viewer. */
  fileSource: (projectId: string, path: string) =>
    request<FileSource>(
      `/projects/${encodeURIComponent(projectId)}/files/source?${new URLSearchParams({ path }).toString()}`,
    ),

  /** Whether the ingest and audit workers are running (503 broker_unavailable without RabbitMQ). */
  workers: () => request<Workers>("/workers"),

  listAudits: async (projectId: string): Promise<AuditRunListItem[]> =>
    (await request<{ items: AuditRunListItem[] }>(`/projects/${encodeURIComponent(projectId)}/audits`))
      .items,

  /** Queues an audit of one chapter (202); the run starts as QUEUED. */
  startAudit: (projectId: string, start: AuditStart) =>
    request<AuditRun>(
      `/projects/${encodeURIComponent(projectId)}/audits`,
      json({
        file_path: start.filePath,
        section_heading: start.sectionHeading || undefined,
        bib_path: start.bibPath || undefined,
      }),
    ),

  auditReport: (runId: string) =>
    request<AuditReport>(`/audits/${encodeURIComponent(runId)}/report`),

  /** Records the author's decision on a suggested patch (PENDING undoes it).
   * `remember` with DISMISSED keeps (true) or forgets (false) the finding as a
   * remembered exception; omitted, the memory is left as it is. */
  reviewPatch: (patchId: string, reviewState: ReviewState, remember?: boolean) =>
    request<ReportPatch>(`/patches/${encodeURIComponent(patchId)}`, {
      method: "PATCH",
      body: JSON.stringify(
        remember === undefined
          ? { review_state: reviewState }
          : { review_state: reviewState, remember },
      ),
    }),

  /** The knowledge graph around one audited claim (W3-08). */
  claimLineage: (runId: string, claimId: string) =>
    request<ClaimLineage>(
      `/audits/${encodeURIComponent(runId)}/claims/${encodeURIComponent(claimId)}/lineage`,
    ),

  /** The project's papers and the relations asked for (all three without any). */
  projectGraph: (projectId: string, relations: readonly ExplorerRelation[] = []) => {
    const query = new URLSearchParams(relations.map((relation) => ["relation", relation]));
    const suffix = relations.length > 0 ? `?${query.toString()}` : "";
    return request<ProjectGraph>(`/projects/${encodeURIComponent(projectId)}/graph${suffix}`);
  },
};

/** A sentence for the person, for any error the API client throws. */
export function describeError(error: unknown): string {
  if (error instanceof NetworkError) return error.message;
  if (error instanceof ApiError) {
    if (error.code === "validation_failed" && error.errors[0]) return error.errors[0].msg;
    return error.detail ?? `Something went wrong (${error.code}).`;
  }
  return "Something went wrong.";
}
