import type { components } from "./schema";

export type Schemas = components["schemas"];
export type Repo = Schemas["RepoOut"];
export type RepoDetail = Schemas["RepoDetail"];
export type Job = Schemas["JobOut"];
export type FileEntry = Schemas["FileEntry"];
export type FileContent = Schemas["FileContent"];
export type FileDeps = Schemas["FileDeps"];
export type SymbolOut = Schemas["SymbolOut"];
export type Health = Schemas["Health"];
export type PackageOut = Schemas["PackageOut"];
export type Source = Schemas["SourceOut"];
export type RetrievalInfo = Schemas["RetrievalInfo"];
export type SearchResponse = Schemas["SearchResponse"];
export type AskRequest = Schemas["AskRequestIn"];
export type AskResponse = Schemas["AskResponse"];
export type RetrievalMode = NonNullable<AskRequest["mode"]>;
export type Filters = Schemas["FiltersIn"];
export type Pipeline = NonNullable<AskRequest["pipeline"]>;
export type AgentInfo = Schemas["AgentInfo"];
/** A trace entry (plan | tool | limit | review), or a live `tool_call` notice while the agent works. */
export type AgentStep = Schemas["AgentStep"] & Record<string, unknown>;

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    cache: "no-store",
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* not json */
    }
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

const q = (params: Record<string, string>) => new URLSearchParams(params).toString();

export const api = {
  health: () => request<Health>("/health"),
  listRepos: () => request<Repo[]>("/repos"),
  getRepo: (id: number) => request<RepoDetail>(`/repos/${id}`),
  createRepo: (body: Schemas["RepoCreate"]) =>
    request<Schemas["RepoCreated"]>("/repos", { method: "POST", body: JSON.stringify(body) }),
  reindex: (id: number, force = false) =>
    request<Schemas["RepoCreated"]>(`/repos/${id}/reindex?force=${force}`, { method: "POST" }),
  deleteRepo: (id: number) => request<void>(`/repos/${id}`, { method: "DELETE" }),
  getJob: (id: number) => request<Job>(`/jobs/${id}`),
  listFiles: (id: number) => request<FileEntry[]>(`/repos/${id}/files`),
  getFile: (id: number, path: string) => request<FileContent>(`/repos/${id}/file?${q({ path })}`),
  fileDeps: (id: number, path: string) => request<FileDeps>(`/repos/${id}/file/deps?${q({ path })}`),
  packages: (id: number) => request<PackageOut[]>(`/repos/${id}/packages`),
  search: (id: number, body: Schemas["SearchRequest"]) =>
    request<SearchResponse>(`/repos/${id}/search`, { method: "POST", body: JSON.stringify(body) }),
};

export interface AskHandlers {
  /** `retrieval` is undefined for the agentic pipeline (sources are tool evidence). */
  onSources?: (sources: Source[], retrieval: RetrievalInfo | undefined) => void;
  onToken?: (text: string) => void;
  onFinal?: (final: AskResponse) => void;
  /** Agentic pipeline: plan, live tool_call notices, tool results, limits, review verdicts. */
  onStep?: (step: AgentStep) => void;
  /** Agentic pipeline: a reviewed retry is about to rewrite the answer. */
  onReset?: () => void;
}

/**
 * POST /repos/{id}/ask and consume its Server-Sent Events stream with fetch (EventSource can't
 * POST). Resolves with the final payload; abort via `signal` stops generation server-side too.
 */
export async function streamAsk(
  id: number,
  body: AskRequest,
  handlers: AskHandlers,
  signal?: AbortSignal,
): Promise<AskResponse> {
  const res = await fetch(`/api/repos/${id}/ask`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({ ...body, stream: true }),
    signal,
    cache: "no-store",
  });
  if (!res.ok || !res.body) {
    let detail = res.statusText;
    try {
      const j = await res.json();
      detail = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail ?? j);
    } catch {
      /* not json */
    }
    throw new ApiError(res.status, detail);
  }
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buf = "";
  let final: AskResponse | undefined;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += value;
    let sep: number;
    while ((sep = buf.indexOf("\n\n")) >= 0) {
      const raw = buf.slice(0, sep);
      buf = buf.slice(sep + 2);
      let event = "message";
      let data = "";
      for (const line of raw.split("\n")) {
        if (line.startsWith("event: ")) event = line.slice(7);
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      if (!data) continue;
      const payload = JSON.parse(data);
      if (event === "sources") handlers.onSources?.(payload.sources, payload.retrieval ?? undefined);
      else if (event === "step") handlers.onStep?.(payload as AgentStep);
      else if (event === "reset") handlers.onReset?.();
      else if (event === "token") handlers.onToken?.(payload.text);
      else if (event === "final") {
        final = payload as AskResponse;
        handlers.onFinal?.(final);
      } else if (event === "error") throw new ApiError(500, payload.detail ?? "stream failed");
    }
  }
  if (!final) throw new ApiError(500, "stream ended without a final answer");
  return final;
}
