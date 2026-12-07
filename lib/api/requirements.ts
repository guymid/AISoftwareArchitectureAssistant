import { type Schemas, type Source } from "./client";
import { req } from "./analysis";

/** Requirements analysis (Stage 5). The plan output is free-form JSON on the API; these types
 * mirror backend/app/requirements/schema.py. */

export type PlanSummary = Schemas["RequirementPlanSummary"];
export type PlanRow = Schemas["RequirementPlanOut"];
export type PlanStarted = Schemas["RequirementStarted"];
export type StartIn = Schemas["RequirementStartIn"];

export type Level = "high" | "medium" | "low";

export interface OpenQuestion {
  question: string;
  why: string;
  default_assumption: string;
}

export interface Clarification {
  summary: string;
  assumptions: string[];
  open_questions: OpenQuestion[];
  out_of_scope: string[];
}

export interface Requirement {
  id: string;
  kind: "functional" | "non_functional";
  text: string;
  acceptance_criteria: string[];
  priority: "must" | "should" | "could";
}

export interface AffectedFile {
  path: string;
  symbols: string[];
  change: "modify" | "reference";
  reason: string;
  requirement_ids: string[];
  evidence: number[];
  verified: boolean;
  missing_symbols: string[];
}

export interface FileChange {
  path: string;
  action: "create" | "modify" | "delete";
  symbols: string[];
  /** symbols the change adds (older plans have none) */
  new_symbols?: string[];
  summary: string;
  verified: boolean;
  missing_symbols: string[];
}

export interface Task {
  id: string;
  title: string;
  description: string;
  kind: string;
  requirement_ids: string[];
  changes: FileChange[];
  depends_on: string[];
  estimate_hours: number;
  risk: Level;
}

export interface Plan {
  approach: string;
  tasks: Task[];
  new_components: { name: string; path: string; purpose: string }[];
  data_changes: string[];
  api_changes: string[];
  test_strategy: string[];
  risks: { risk: string; likelihood: Level; impact: Level; mitigation: string }[];
  sequence: string[];
  total_hours: number;
  effort_confidence: Level;
}

export interface ReviewIssue {
  kind: string;
  severity: "error" | "warning" | "info";
  message: string;
  ref: string;
}

export interface ReviewStats {
  tasks: number;
  requirements: number;
  requirements_covered: number;
  files_referenced: number;
  files_verified: number;
  files_created: number;
  symbols_referenced: number;
  symbols_verified: number;
  symbol_existence_rate: number | null;
  errors: number;
  warnings: number;
}

export interface Review {
  passed: boolean;
  rounds: number;
  issues: ReviewIssue[];
  stats: ReviewStats;
  history: (ReviewStats & { round: number })[];
}

export interface PlanOutput {
  prompt_version: string;
  snapshot_id: number;
  commit_sha: string | null;
  input: { text: string; source_url?: string };
  clarification: Clarification;
  requirements: Requirement[];
  affected: AffectedFile[];
  plan: Plan;
  review: Review;
  evidence: Source[];
  trace: Record<string, unknown>[];
  warnings: string[];
}

export const REQUIREMENT_STAGES = ["load", "clarify", "decompose", "map", "plan", "review", "done"];

export const requirementsApi = {
  list: (id: number) => req<PlanSummary[]>(`/repos/${id}/requirements`),
  get: (id: number, planId: number) => req<PlanRow>(`/repos/${id}/requirements/${planId}`),
  start: (id: number, body: StartIn) =>
    req<PlanStarted>(`/repos/${id}/requirements`, { method: "POST", body: JSON.stringify(body) }),
  remove: (id: number, planId: number) => req<void>(`/repos/${id}/requirements/${planId}`, { method: "DELETE" }),
  setDone: (id: number, planId: number, taskId: string, done: boolean) =>
    req<string[]>(`/repos/${id}/requirements/${planId}/tasks/${encodeURIComponent(taskId)}`, {
      method: "PUT",
      body: JSON.stringify({ done }),
    }),
  markdownUrl: (id: number, planId: number) => `/api/repos/${id}/requirements/${planId}/plan.md`,
  issuesUrl: (id: number, planId: number) => `/api/repos/${id}/requirements/${planId}/issues.json`,
};
