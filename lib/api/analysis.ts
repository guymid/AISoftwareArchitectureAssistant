import { ApiError, type Schemas, type Source } from "./client";

/** Architecture analysis (Stage 4). Facts are free-form JSON on the API; these types mirror
 * backend/app/analysis/facts.py and interpret.py. */

export type Rule = Schemas["RuleOut"];
export type RuleCheck = Schemas["RuleCheckOut"];
export type AnalysisStarted = Schemas["AnalysisStarted"];
export type Layer = "presentation" | "application" | "infrastructure" | "domain";

export interface ModuleRow {
  module: string;
  files: number;
  lines: number;
  types: number;
  abstract_types: number;
  ca: number;
  ce: number;
  instability: number | null;
  abstractness: number;
  distance: number | null;
  zone: "pain" | "uselessness" | null;
  layer: Layer | null;
  in_cycle: boolean;
}

export interface ModuleEdge {
  src: string;
  dst: string;
  imports: number;
  in_cycle: boolean;
}

export interface Cycle {
  members: string[];
  example: string[];
}

export interface Violation {
  src: string;
  dst: string;
  src_layer?: Layer;
  dst_layer?: Layer;
}

export interface Facts {
  snapshot_id: number;
  commit_sha: string | null;
  summary: {
    files: number;
    code_files: number;
    test_files: number;
    lines: number;
    modules: number;
    types: number;
    import_edges: number;
    languages: Record<string, number>;
  };
  modules: ModuleRow[];
  module_edges: ModuleEdge[];
  cycles: { modules: Cycle[]; files: Cycle[]; file_cycle_count: number };
  fan: { fan_in: { path: string; count: number }[]; fan_out: { path: string; count: number }[] };
  layers: {
    order: Layer[];
    files: Partial<Record<Layer, number>>;
    coverage: number;
    matrix: { src: Layer; dst: Layer; imports: number }[];
    violation_count: number;
    violations: Violation[];
  };
  god_classes: {
    name: string;
    path: string;
    start_line: number;
    end_line: number;
    methods: number;
    lines: number;
    coupling: number;
    exceeds: string[];
  }[];
  long_functions: { name: string; path: string; start_line: number; end_line: number; lines: number }[];
  hotspots: {
    available: boolean;
    reason?: string;
    commits_scanned?: number;
    items: { path: string; commits: number; lines_changed: number; complexity: number; score: number }[];
  };
  dependencies: {
    total: number;
    by_ecosystem: Record<string, Record<string, number>>;
    conflicts: { ecosystem: string; name: string; versions: { version: string; manifest: string; scope: string }[] }[];
    duplicates: { ecosystem: string; name: string; manifest: string; scopes: string[] }[];
    unpinned: { ecosystem: string; name: string; version: string | null; manifest: string }[];
    possibly_unused: { ecosystem: string; name: string; manifest: string }[];
    possibly_unused_note: string;
    outdated: { name: string; declared: string; latest: string; majors_behind: number; manifest: string }[] | null;
  };
  naming: { role: string; files: number; classes: number; examples: string[] }[];
  rules: RuleCheck[];
  thresholds: { god_class: Record<string, number>; long_function_lines: number };
  drift: {
    previous_commit: string | null;
    new_module_cycles: string[];
    resolved_module_cycles: string[];
    new_layer_violations: Violation[];
    layer_violations_delta: number;
    rules: { rule: string; before: number; after: number }[];
  } | null;
  elapsed_ms: number;
}

export interface PatternAssessment {
  name: string;
  present: boolean;
  confidence: "high" | "medium" | "low" | null;
  evidence: number[];
  rationale: string;
  note: string | null;
}

export interface Problem {
  title: string;
  severity: "high" | "medium" | "low";
  category: string;
  evidence: number[];
  metrics: string;
  impact: string;
  refactoring: string;
  origin: "llm" | "static";
}

export interface Report {
  prompt_version: string;
  summary: string;
  summary_invalid_citations: number[];
  patterns: PatternAssessment[];
  problems: Problem[];
  diagrams: {
    context: string;
    container: string;
    components: { container: string; code: string }[];
    modules: string;
    validation: Record<string, string[]>;
  };
  evidence: Source[];
  warnings: string[];
}

export type AnalysisRow = Omit<Schemas["AnalysisReportOut"], "output"> & { output: Partial<Report> };

export async function req<T>(path: string, init?: RequestInit): Promise<T> {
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

export const analysisApi = {
  facts: (id: number) => req<Facts>(`/repos/${id}/analysis/facts`),
  /** null when no analysis has been run for the current snapshot */
  latest: async (id: number): Promise<AnalysisRow | null> => {
    try {
      return await req<AnalysisRow>(`/repos/${id}/analysis`);
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) return null;
      throw e;
    }
  },
  start: (id: number) => req<AnalysisStarted>(`/repos/${id}/analysis`, { method: "POST", body: "{}" }),
  reportUrl: (id: number) => `/api/repos/${id}/analysis/report.md`,
  rules: (id: number) => req<Rule[]>(`/repos/${id}/rules`),
  checkRule: (id: number, text: string) =>
    req<RuleCheck>(`/repos/${id}/rules/check`, { method: "POST", body: JSON.stringify({ text }) }),
  addRule: (id: number, text: string) =>
    req<Rule>(`/repos/${id}/rules`, { method: "POST", body: JSON.stringify({ text }) }),
  deleteRule: (id: number, ruleId: number) => req<void>(`/repos/${id}/rules/${ruleId}`, { method: "DELETE" }),
};
