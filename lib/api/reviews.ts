import { type Schemas, type Source } from "./client";
import { req } from "./analysis";

/** Multi-agent review (Stage 6). The output is free-form JSON on the API; these types mirror
 * backend/app/review/graph.py. */

export type ReviewSummary = Schemas["ReviewSummary"];
export type ReviewRow = Schemas["ReviewOut"];
export type ReviewStarted = Schemas["ReviewStarted"];
export type ReviewStartIn = Schemas["ReviewStartIn"];

export type Severity = "critical" | "high" | "medium" | "low";
export type Role = "architecture" | "security" | "feasibility";
export type TriageStatus = "accepted" | "rejected" | "open";
export type Verdict = "request_changes" | "approve_with_changes" | "approve";

export const SEVERITIES: Severity[] = ["critical", "high", "medium", "low"];
export const ROLES: Role[] = ["architecture", "security", "feasibility"];

export interface Finding {
  id: string;
  title: string;
  category: string;
  severity: Severity;
  confidence: "high" | "medium" | "low";
  path: string | null;
  line: number | null;
  description: string;
  recommendation: string;
  evidence: number[];
  reviewers: Role[];
  severity_votes: Partial<Record<Role, Severity>>;
  conflict: boolean;
  /** llm: a reviewer reported it; static: a high-precision static check no reviewer dismissed */
  origin: "llm" | "static" | "llm+static";
  candidate: string | null;
  rule: string | null;
  score: number;
}

export interface Dismissed {
  reviewer: Role;
  key: string;
  title: string;
  path: string | null;
  line: number | null;
  reason: string;
}

export interface ReviewerStats {
  findings: number;
  dismissed: number;
  candidates: number;
  steps: number;
  tool_calls: number;
  elapsed_ms: number;
}

export interface ReviewOutput {
  prompt_version: string;
  snapshot_id: number;
  commit_sha: string | null;
  target: { kind: "snapshot" | "plan" | "diff"; title: string; description: string; plan_id?: number; base?: string; head?: string };
  summary: string;
  verdict: Verdict;
  findings: Finding[];
  dismissed: Dismissed[];
  reviewers: Partial<Record<Role, ReviewerStats>>;
  stats: {
    findings: number;
    by_severity: Record<Severity, number>;
    llm: number;
    static_backfill: number;
    multi_reviewer: number;
    conflicts: number;
  };
  evidence: Source[];
  trace: Record<string, unknown>[];
  warnings: string[];
}

export type Triage = Record<string, { status: TriageStatus; note?: string }>;

export const REVIEW_STAGES = ["prepare", "reviewers", "synthesize", "done"];

export const reviewsApi = {
  list: (id: number) => req<ReviewSummary[]>(`/repos/${id}/reviews`),
  get: (id: number, reviewId: number) => req<ReviewRow>(`/repos/${id}/reviews/${reviewId}`),
  start: (id: number, body: ReviewStartIn) =>
    req<ReviewStarted>(`/repos/${id}/reviews`, { method: "POST", body: JSON.stringify(body) }),
  remove: (id: number, reviewId: number) => req<void>(`/repos/${id}/reviews/${reviewId}`, { method: "DELETE" }),
  triage: (id: number, reviewId: number, fid: string, status: TriageStatus, note?: string) =>
    req<Triage>(`/repos/${id}/reviews/${reviewId}/findings/${encodeURIComponent(fid)}`, {
      method: "PUT",
      body: JSON.stringify({ status, note: note || null }),
    }),
  markdownUrl: (id: number, reviewId: number) => `/api/repos/${id}/reviews/${reviewId}/report.md`,
};
