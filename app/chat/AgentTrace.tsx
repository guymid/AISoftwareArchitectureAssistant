"use client";

import { useState } from "react";
import { Badge } from "@/app/_components/ui";
import type { AgentStep } from "@/lib/api/client";

/** First string argument (query, path, pattern, sql…) as a short summary of a tool call. */
function summary(args: unknown): string {
  if (!args || typeof args !== "object") return "";
  const vals = Object.values(args as Record<string, unknown>);
  const first = vals.find((v) => typeof v === "string" && v) as string | undefined;
  const text = first ?? JSON.stringify(args);
  return text.length > 90 ? `${text.slice(0, 89)}…` : text;
}

function evidenceRange(ids: unknown): string {
  if (!Array.isArray(ids) || ids.length === 0) return "";
  const nums = ids as number[];
  return nums.length === 1 ? `[${nums[0]}]` : `[${nums[0]}–${nums[nums.length - 1]}]`;
}

/** The agent's work as it happens: plan, each tool call and result, limits, review verdicts. */
export function AgentTrace({ steps, streaming }: { steps: AgentStep[]; streaming: boolean }) {
  const [userOpen, setUserOpen] = useState<boolean>();
  const open = userOpen ?? streaming;
  const done = steps.filter((s) => s.kind === "tool");
  // live notices that arrived after the last finished tool round
  const lastDone = steps.findLastIndex((s) => s.kind === "tool");
  const pending = streaming ? steps.slice(lastDone + 1).filter((s) => s.kind === "tool_call") : [];
  const reviews = steps.filter((s) => s.kind === "review");
  const lastReview = reviews.at(-1);

  return (
    <div className="border-b border-line px-4 py-2 text-xs">
      <button onClick={() => setUserOpen(!open)} className="flex w-full items-center gap-2 text-left text-muted">
        <span className="font-mono">{open ? "▾" : "▸"}</span>
        <span>
          Agent · {done.length} tool call{done.length === 1 ? "" : "s"}
          {streaming && pending.length > 0 && ` · calling ${pending.map((p) => p.name).join(", ")}…`}
        </span>
        {lastReview && (
          <Badge tone={lastReview.verdict === "pass" ? "ok" : "warn"}>
            review {String(lastReview.verdict)}
            {reviews.length > 1 ? ` (round ${reviews.length})` : ""}
          </Badge>
        )}
      </button>
      {open && (
        <ol className="mt-2 space-y-1">
          {steps.map((s, i) => {
            if (s.kind === "plan") {
              const items = (s.items as string[]) ?? [];
              return (
                <li key={i} className="text-muted">
                  <span className="font-medium text-foreground">Plan</span>
                  <ol className="ml-4 list-decimal">
                    {items.map((it) => (
                      <li key={it}>{it}</li>
                    ))}
                  </ol>
                </li>
              );
            }
            if (s.kind === "tool") {
              return (
                <li key={i} className="flex items-baseline gap-2" title={String(s.preview ?? "")}>
                  <span className={s.ok ? "text-ok" : "text-bad"}>{s.ok ? "✓" : "✗"}</span>
                  <span className="font-mono">{String(s.name)}</span>
                  <span className="min-w-0 flex-1 truncate text-muted">{summary(s.args)}</span>
                  <span className="shrink-0 font-mono text-accent">{evidenceRange(s.evidence)}</span>
                  <span className="shrink-0 tabular-nums text-muted">{Math.round(Number(s.elapsed_ms))} ms</span>
                </li>
              );
            }
            if (s.kind === "limit") {
              return (
                <li key={i} className="text-warn">
                  Stopped investigating: {String(s.reason).replaceAll("_", " ")}
                </li>
              );
            }
            if (s.kind === "review") {
              const problems = (s.problems as string[]) ?? [];
              return (
                <li key={i} className={s.verdict === "pass" ? "text-ok" : "text-warn"}>
                  Review {String(s.round)}: {String(s.verdict)}
                  {problems.length > 0 && (
                    <ul className="ml-4 list-disc text-muted">
                      {problems.map((p) => (
                        <li key={p}>{p}</li>
                      ))}
                    </ul>
                  )}
                </li>
              );
            }
            return null; // live tool_call notices are summarised in the header
          })}
          {streaming && <li className="text-muted">…</li>}
        </ol>
      )}
    </div>
  );
}
