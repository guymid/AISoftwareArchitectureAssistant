"use client";

import Link from "next/link";
import { useCallback, useState } from "react";
import { Badge, Card, ErrorNote, Stat } from "@/app/_components/ui";
import {
  REQUIREMENT_STAGES,
  requirementsApi,
  type AffectedFile,
  type FileChange,
  type PlanOutput,
  type Review,
  type Task,
} from "@/lib/api/requirements";
import { useAsync } from "@/lib/hooks";
import { JobProgress } from "../JobProgress";
import { Chip, EvidenceList } from "../architecture/Evidence";

const LEVEL_TONE = { high: "bad", medium: "warn", low: "neutral" } as const;
const SEVERITY_TONE = { error: "bad", warning: "warn", info: "neutral" } as const;

export function PlanDetail({ repoId, planId, onChanged, onDeleted }: {
  repoId: number;
  planId: number;
  onChanged: () => void;
  onDeleted: () => void;
}) {
  const plan = useAsync(() => requirementsApi.get(repoId, planId), [repoId, planId]);
  const [done, setDone] = useState<string[]>();
  const [evidence, setEvidence] = useState<number | null>(null);
  const [error, setError] = useState<Error>();
  const reload = plan.reload;
  const onJobDone = useCallback(() => {
    reload();
    onChanged();
  }, [reload, onChanged]);

  if (plan.error) return <ErrorNote error={plan.error} />;
  const row = plan.data;
  if (!row) return <p className="text-sm text-muted">Loading…</p>;

  if (row.status === "running") {
    return row.job_id ? (
      <JobProgress jobId={row.job_id} onDone={onJobDone} stages={REQUIREMENT_STAGES} title={`Planning: ${row.title}`} />
    ) : (
      <p className="text-sm text-muted">
        Waiting for the worker…{" "}
        <button onClick={reload} className="text-accent hover:underline">
          Refresh
        </button>
      </p>
    );
  }
  if (row.status === "failed") {
    return (
      <Card title={row.title}>
        <ErrorNote error={new Error(row.error ?? "the plan failed")} />
        <DeleteButton repoId={repoId} planId={planId} onDeleted={onDeleted} onError={setError} />
        <ErrorNote error={error} />
      </Card>
    );
  }

  const out = row.output as unknown as PlanOutput;
  const doneTasks = done ?? row.done_tasks;
  const m = row.metrics as { elapsed_ms?: number; prompt_tokens?: number; completion_tokens?: number; llm_calls?: number };
  const stats = out.review.stats;
  const tasks = new Map(out.plan.tasks.map((t) => [t.id, t]));
  const ordered = (out.plan.sequence.length ? out.plan.sequence : [...tasks.keys()])
    .map((tid) => tasks.get(tid))
    .filter((t): t is Task => t != null);
  const showEvidence = (n: number) => {
    setEvidence(n);
    requestAnimationFrame(() => document.getElementById(`evidence-${n}`)?.scrollIntoView({ block: "nearest" }));
  };

  async function toggle(taskId: string, value: boolean) {
    setError(undefined);
    const prev = doneTasks;
    setDone(value ? [...prev, taskId] : prev.filter((t) => t !== taskId));
    try {
      setDone(await requirementsApi.setDone(repoId, planId, taskId, value));
      onChanged();
    } catch (e) {
      setDone(prev);
      setError(e as Error);
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h2 className="text-xl font-semibold tracking-tight">{row.title}</h2>
          <p className="mt-1 text-xs text-muted">
            {new Date(row.created_at).toLocaleString()} · {row.model ?? ""} · prompt {out.prompt_version}
            {out.commit_sha && ` · commit ${out.commit_sha.slice(0, 10)}`}
            {out.input.source_url && (
              <>
                {" · "}
                <a href={out.input.source_url} className="text-accent hover:underline" rel="noreferrer noopener" target="_blank">
                  source issue
                </a>
              </>
            )}
          </p>
        </div>
        <div className="flex flex-wrap gap-2 print:hidden">
          <Link
            href={`/repos/${repoId}/reviews?plan=${planId}`}
            title="Architecture, security and feasibility review of this plan"
            className="rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-white"
          >
            Review this plan
          </Link>
          <a href={requirementsApi.markdownUrl(repoId, planId)} className="rounded-md border border-line px-3 py-1.5 text-sm hover:bg-foreground/5">
            Export Markdown
          </a>
          <a
            href={requirementsApi.issuesUrl(repoId, planId)}
            title="One issue per task as JSON (title, body, labels); nothing is posted to GitHub"
            className="rounded-md border border-line px-3 py-1.5 text-sm hover:bg-foreground/5"
          >
            GitHub issues (JSON)
          </a>
          <button onClick={() => window.print()} className="rounded-md border border-line px-3 py-1.5 text-sm hover:bg-foreground/5">
            Print / PDF
          </button>
          <DeleteButton repoId={repoId} planId={planId} onDeleted={onDeleted} onError={setError} />
        </div>
      </div>
      <ErrorNote error={error} />

      <div className="grid grid-cols-2 gap-4 rounded-lg border border-line p-4 sm:grid-cols-3 xl:grid-cols-6">
        <Stat label="Requirements covered" value={`${stats.requirements_covered}/${stats.requirements}`} />
        <Stat label="Tasks done" value={`${doneTasks.length}/${stats.tasks}`} />
        <Stat label="Estimate" value={`${out.plan.total_hours} h`} />
        <Stat
          label="References verified"
          value={stats.symbol_existence_rate == null ? "–" : `${Math.round(stats.symbol_existence_rate * 100)}%`}
        />
        <Stat label="Review" value={<Badge tone={out.review.passed ? "ok" : "bad"}>{out.review.passed ? "passed" : `${stats.errors} errors`}</Badge>} />
        <Stat label="Time" value={m.elapsed_ms ? `${Math.round(m.elapsed_ms / 1000)} s` : "–"} />
      </div>

      <Card title="Requirement">
        <blockquote className="whitespace-pre-wrap border-l-2 border-line pl-3 text-sm text-muted">{out.input.text}</blockquote>
        {out.clarification.summary && <p className="mt-3 text-sm">{out.clarification.summary}</p>}
        <div className="mt-3 grid gap-4 md:grid-cols-2">
          <List title="Assumptions" items={out.clarification.assumptions} />
          <List title="Out of scope" items={out.clarification.out_of_scope} />
        </div>
        {out.clarification.open_questions.length > 0 && (
          <div className="mt-4">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-muted">Open questions</h3>
            <ul className="mt-1 space-y-2 text-sm">
              {out.clarification.open_questions.map((q, i) => (
                <li key={i}>
                  <span className="font-medium">{q.question}</span>
                  {q.why && <span className="text-muted"> · {q.why}</span>}
                  {q.default_assumption && <div className="text-xs text-muted">Assumed until answered: {q.default_assumption}</div>}
                </li>
              ))}
            </ul>
          </div>
        )}
      </Card>

      <Card title="Requirements">
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-muted">
              <tr>
                <th className="py-1 pr-3 font-medium">Id</th>
                <th className="py-1 pr-3 font-medium">Requirement</th>
                <th className="py-1 pr-3 font-medium">Priority</th>
                <th className="py-1 font-medium">Covered by</th>
              </tr>
            </thead>
            <tbody>
              {out.requirements.map((r) => {
                const by = ordered.filter((t) => t.requirement_ids.includes(r.id)).map((t) => t.id);
                return (
                  <tr key={r.id} className="border-t border-line align-top">
                    <td className="py-2 pr-3 font-mono text-xs">{r.id}</td>
                    <td className="py-2 pr-3">
                      {r.text}
                      {r.acceptance_criteria.length > 0 && (
                        <ul className="mt-1 list-disc pl-5 text-xs text-muted">
                          {r.acceptance_criteria.map((a, i) => (
                            <li key={i}>{a}</li>
                          ))}
                        </ul>
                      )}
                    </td>
                    <td className="py-2 pr-3">
                      <Badge tone={r.priority === "must" ? "warn" : "neutral"}>{r.priority}</Badge>
                      {r.kind === "non_functional" && <div className="mt-1 text-xs text-muted">non-functional</div>}
                    </td>
                    <td className="py-2 font-mono text-xs">{by.length ? by.join(", ") : <Badge tone="bad">none</Badge>}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Card>

      <Card title={`Affected code (${out.affected.length} files)`}>
        <ul className="space-y-2 text-sm">
          {out.affected.map((a) => (
            <AffectedRow key={a.path} a={a} repoId={repoId} onCite={showEvidence} max={out.evidence.length} />
          ))}
          {out.affected.length === 0 && <li className="text-muted">The mapping found no existing files.</li>}
        </ul>
      </Card>

      <Card title={`Plan · ${ordered.length} tasks · ${out.plan.total_hours} h (confidence ${out.plan.effort_confidence})`}>
        {out.plan.approach && <p className="mb-4 text-sm">{out.plan.approach}</p>}
        <ol className="space-y-3">
          {ordered.map((t, i) => (
            <TaskRow key={t.id} t={t} n={i + 1} done={doneTasks.includes(t.id)} onToggle={(v) => toggle(t.id, v)} repoId={repoId} />
          ))}
        </ol>
        <div className="mt-6 grid gap-4 md:grid-cols-2">
          <List title="Data and schema changes" items={out.plan.data_changes} />
          <List title="API changes" items={out.plan.api_changes} />
          <List title="Test strategy" items={out.plan.test_strategy} />
          <List
            title="New components"
            items={out.plan.new_components.map((c) => `${c.name}${c.path ? ` (${c.path})` : ""}${c.purpose ? `: ${c.purpose}` : ""}`)}
          />
        </div>
        {out.plan.risks.length > 0 && (
          <div className="mt-6">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-muted">Risks</h3>
            <ul className="mt-1 space-y-2 text-sm">
              {out.plan.risks.map((r, i) => (
                <li key={i} className="flex flex-wrap items-baseline gap-2">
                  <Badge tone={LEVEL_TONE[r.impact] ?? "neutral"}>impact {r.impact}</Badge>
                  <span className="text-xs text-muted">likelihood {r.likelihood}</span>
                  <span>{r.risk}</span>
                  {r.mitigation && <span className="w-full pl-1 text-xs text-muted">Mitigation: {r.mitigation}</span>}
                </li>
              ))}
            </ul>
          </div>
        )}
      </Card>

      <ReviewCard review={out.review} warnings={out.warnings} />

      <Card title={`Evidence (${out.evidence.length})`} className="print:hidden">
        <p className="mb-2 text-xs text-muted">What the mapping agent read. Citation chips above open the matching item.</p>
        <EvidenceList repoId={repoId} items={out.evidence} active={evidence} onToggle={(n) => setEvidence(evidence === n ? null : n)} />
        <Trace trace={out.trace} />
      </Card>
    </div>
  );
}

function List({ title, items }: { title: string; items: string[] }) {
  if (!items.length) return null;
  return (
    <div>
      <h3 className="text-xs font-semibold uppercase tracking-wide text-muted">{title}</h3>
      <ul className="mt-1 list-disc space-y-0.5 pl-5 text-sm">
        {items.map((x, i) => (
          <li key={i}>{x}</li>
        ))}
      </ul>
    </div>
  );
}

function FileLink({ repoId, path, exists }: { repoId: number; path: string; exists: boolean }) {
  return exists ? (
    <Link href={`/repos/${repoId}?path=${encodeURIComponent(path)}`} className="font-mono text-xs text-accent hover:underline">
      {path}
    </Link>
  ) : (
    <span className="font-mono text-xs">{path}</span>
  );
}

function Symbols({ symbols, missing }: { symbols: string[]; missing: string[] }) {
  if (!symbols.length) return null;
  return (
    <span className="flex flex-wrap gap-1">
      {symbols.map((s) => {
        const bad = missing.includes(s);
        return (
          <code
            key={s}
            title={bad ? "not found in this file" : undefined}
            className={`rounded px-1 text-[11px] ${bad ? "bg-bad/15 text-bad" : "bg-foreground/10"}`}
          >
            {s}
            {bad && " ⚠"}
          </code>
        );
      })}
    </span>
  );
}

function AffectedRow({ a, repoId, onCite, max }: { a: AffectedFile; repoId: number; onCite: (n: number) => void; max: number }) {
  return (
    <li className="rounded-md border border-line px-3 py-2">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={a.change === "modify" ? "warn" : "neutral"}>{a.change}</Badge>
        <FileLink repoId={repoId} path={a.path} exists />
        {a.requirement_ids.length > 0 && <span className="text-xs text-muted">{a.requirement_ids.join(", ")}</span>}
        <span className="ml-auto">
          {a.evidence.map((n) => (
            <Chip key={n} n={n} onCite={onCite} invalid={n < 1 || n > max} />
          ))}
        </span>
      </div>
      {a.reason && <p className="mt-1 text-sm text-muted">{a.reason}</p>}
      <div className="mt-1">
        <Symbols symbols={a.symbols} missing={a.missing_symbols} />
      </div>
    </li>
  );
}

const ACTION_TONE = { create: "ok", modify: "warn", delete: "bad" } as const;

function ChangeRow({ c, repoId }: { c: FileChange; repoId: number }) {
  return (
    <li className="flex flex-wrap items-center gap-2">
      <Badge tone={ACTION_TONE[c.action]}>{c.action}</Badge>
      <FileLink repoId={repoId} path={c.path} exists={c.action !== "create" && c.verified} />
      {!c.verified && <Badge tone="bad">not in the repository</Badge>}
      <Symbols symbols={c.symbols} missing={c.missing_symbols} />
      {(c.new_symbols ?? []).map((s) => (
        <code key={s} title="added by this change" className="rounded bg-ok/15 px-1 text-[11px] text-ok">
          + {s}
        </code>
      ))}
      {c.summary && <span className="w-full pl-1 text-xs text-muted">{c.summary}</span>}
    </li>
  );
}

function TaskRow({ t, n, done, onToggle, repoId }: {
  t: Task;
  n: number;
  done: boolean;
  onToggle: (v: boolean) => void;
  repoId: number;
}) {
  return (
    <li className="rounded-md border border-line p-3">
      <label className="flex cursor-pointer items-start gap-3">
        <input type="checkbox" checked={done} onChange={(e) => onToggle(e.target.checked)} className="mt-1 size-4 accent-[var(--color-accent)]" />
        <span className="min-w-0 flex-1">
          <span className={`font-medium ${done ? "text-muted line-through" : ""}`}>
            {n}. <span className="font-mono text-xs">{t.id}</span> {t.title}
          </span>
          <span className="mt-1 flex flex-wrap items-center gap-2 text-xs text-muted">
            <Badge>{t.kind}</Badge>
            <span>{t.estimate_hours} h</span>
            <Badge tone={LEVEL_TONE[t.risk] ?? "neutral"}>risk {t.risk}</Badge>
            {t.requirement_ids.length > 0 && <span>implements {t.requirement_ids.join(", ")}</span>}
            {t.depends_on.length > 0 && <span>after {t.depends_on.join(", ")}</span>}
          </span>
        </span>
      </label>
      {t.description && <p className="mt-2 pl-7 text-sm text-muted">{t.description}</p>}
      {t.changes.length > 0 && (
        <ul className="mt-2 space-y-1.5 pl-7 text-sm">
          {t.changes.map((c, i) => (
            <ChangeRow key={i} c={c} repoId={repoId} />
          ))}
        </ul>
      )}
    </li>
  );
}

function ReviewCard({ review, warnings }: { review: Review; warnings: string[] }) {
  const s = review.stats;
  return (
    <Card title="Review">
      <p className="text-sm">
        <Badge tone={review.passed ? "ok" : "bad"}>{review.passed ? "passed" : "not passed"}</Badge>{" "}
        after {review.rounds} round{review.rounds === 1 ? "" : "s"}: {s.files_verified}/{s.files_referenced} existing files and{" "}
        {s.symbols_verified}/{s.symbols_referenced} symbols the plan names were found in the index; {s.files_created} new files.
      </p>
      {review.history.length > 1 && (
        <p className="mt-1 text-xs text-muted">
          Drafts:{" "}
          {review.history
            .map((h) => `round ${h.round}: ${h.errors} errors, ${h.symbol_existence_rate == null ? "–" : Math.round(h.symbol_existence_rate * 100) + "%"} verified`)
            .join(" → ")}
        </p>
      )}
      {review.issues.length > 0 && (
        <ul className="mt-3 space-y-1 text-sm">
          {review.issues.map((i, k) => (
            <li key={k} className="flex items-baseline gap-2">
              <Badge tone={SEVERITY_TONE[i.severity]}>{i.severity}</Badge>
              <span>{i.message}</span>
            </li>
          ))}
        </ul>
      )}
      {warnings.length > 0 && (
        <details className="mt-3 text-xs text-muted">
          <summary className="cursor-pointer">{warnings.length} pipeline notes</summary>
          <ul className="mt-1 list-disc pl-5">
            {warnings.map((w, i) => (
              <li key={i}>{w}</li>
            ))}
          </ul>
        </details>
      )}
    </Card>
  );
}

function Trace({ trace }: { trace: Record<string, unknown>[] }) {
  const tools = trace.filter((t) => t.kind === "tool");
  if (!tools.length) return null;
  return (
    <details className="mt-4 text-xs text-muted">
      <summary className="cursor-pointer">{tools.length} tool calls</summary>
      <ol className="mt-1 space-y-0.5 font-mono">
        {tools.map((t, i) => (
          <li key={i} className={t.ok ? "" : "text-bad"}>
            {String(t.phase)} · {String(t.name)}({JSON.stringify(t.args).slice(0, 140)})
          </li>
        ))}
      </ol>
    </details>
  );
}

function DeleteButton({ repoId, planId, onDeleted, onError }: {
  repoId: number;
  planId: number;
  onDeleted: () => void;
  onError: (e: Error) => void;
}) {
  return (
    <button
      onClick={async () => {
        if (!confirm("Delete this plan?")) return;
        try {
          await requirementsApi.remove(repoId, planId);
          onDeleted();
        } catch (e) {
          onError(e as Error);
        }
      }}
      className="rounded-md border border-line px-3 py-1.5 text-sm text-bad hover:bg-bad/10"
    >
      Delete
    </button>
  );
}
