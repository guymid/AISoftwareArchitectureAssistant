import { type Schemas } from "./client";
import { req } from "./analysis";

/** Evaluation dashboard (Stage 7): stored eval runs, the CI gate baseline, judge calibration. */

export type EvalOverview = Schemas["EvalOverview"];
export type EvalRun = Schemas["EvalRun"];
export type EvalMetric = Schemas["EvalMetric"];
export type GateOut = Schemas["GateOut"];
export type JudgeCalibration = Schemas["JudgeCalibration"];
export type LabelItem = Schemas["LabelItem"];
export type FaithLabel = "faithful" | "partial" | "unfaithful";

export const KINDS = ["answers", "retrieval", "architecture", "requirements", "review"] as const;
export type Kind = (typeof KINDS)[number];

export const KIND_LABEL: Record<Kind, string> = {
  answers: "Answers",
  retrieval: "Retrieval",
  architecture: "Architecture analysis",
  requirements: "Requirements → plan",
  review: "Multi-agent review",
};

/** Metrics plotted per kind, in display order (keys from backend/evals/registry.py). */
export const KIND_METRICS: Record<Kind, string[]> = {
  answers: [
    "key_fact_recall",
    "cites_expected_file",
    "faithfulness",
    "abstention_accuracy",
    "false_abstention_rate",
    "hallucinated_path_rate",
    "latency_p50_ms",
    "tokens_per_question",
  ],
  retrieval: ["ndcg@8", "recall@5", "mrr", "retrieval_p50_ms"],
  architecture: ["pattern_recall", "pattern_precision", "fact_checks_passed"],
  requirements: ["file_recall", "file_precision", "reference_existence", "plans_passing_review"],
  review: ["detection_rate", "decoy_fp_rate", "unmatched_rate"],
};

export const evalsApi = {
  overview: () => req<EvalOverview>("/evals"),
  labels: () => req<LabelItem[]>("/evals/labels"),
  putLabel: (id: string, label: FaithLabel | null, note = "") =>
    req<LabelItem>(`/evals/labels/${encodeURIComponent(id)}`, {
      method: "PUT",
      body: JSON.stringify({ label, note }),
    }),
};

export function fmtMetric(unit: EvalMetric["unit"] | undefined, v: number | null | undefined): string {
  if (v == null) return "–";
  switch (unit) {
    case "rate":
      return `${(v * 100).toFixed(0)}%`;
    case "ms":
      return v >= 1000 ? `${(v / 1000).toFixed(1)} s` : `${v.toFixed(0)} ms`;
    case "count":
      return Math.round(v).toLocaleString("en");
    default:
      return v.toFixed(3);
  }
}

export const shortModel = (m: string | null | undefined) => (m ? m.replace(/^local:/, "").split("/").pop()! : "–");
export const runDate = (ts: string) => ts.slice(0, 16).replace("T", " ");
