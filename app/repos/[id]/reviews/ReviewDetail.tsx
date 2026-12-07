"use client";

import Link from "next/link";
import { useCallback, useState } from "react";
import { Badge, Card, ErrorNote, Stat } from "@/app/_components/ui";
import {
  REVIEW_STAGES,
  ROLES,
  SEVERITIES,
  reviewsApi,
  type Finding,
  type ReviewOutput,
  type Role,
  type Severity,
  type Triage,
  type TriageStatus,
} from "@/lib/api/reviews";
import { useAsync } from "@/lib/hooks";
import { JobProgress } from "../JobProgress";
import { Chip, EvidenceList } from "../architecture/Evidence";

export const VERDICT = {
  request_changes: { label: "Request changes", short: "changes", tone: "bad" },
  approve_with_changes: { label: "Approve with changes", short: "minor", tone: "warn" },
  approve: { label: "Approve", short: "approve", tone: "ok" },
} as const;

const SEV_TONE: Record<Severity, "bad" | "warn" | "neutral"> = { critical: "bad", high: "bad", medium: "warn", low: "neutral" };
const ORIGIN_LABEL = { llm: "reviewer", static: "static check", "llm+static": "reviewer + static" } as const;
const TRIAGE_FILTERS = ["all", "open", "accepted", "rejected"] as const;

export function ReviewDetail({ repoId, reviewId, onChanged, onDeleted }: {
  repoId: number;
  reviewId: number;
  onChanged: () => void;
  onDeleted: () => void;
}) {
  const review = useAsync(() => reviewsApi.get(repoId, reviewId), [repoId, reviewId]);
  const [triage, setTriage] = useState<Triage>();
  const [evidence, setEvidence] = useState<number | null>(null);
  const [error, setError] = useState<Error>();
  const [sev, setSev] = useState<Severity | "all">("all");
  const [role, setRole] = useState<Role | "all">("all");
  const [status, setStatus] = useState<(typeof TRIAGE_FILTERS)[number]>("all");
  const reload = review.reload;
  const onJobDone = useCallback(() => {
    reload();
    onChanged();
  }, [reload, onChanged]);

  if (review.error) return <ErrorNote error={review.error} />;
  const row = review.data;
  if (!row) return <p className="text-sm text-muted">Loading…</p>;

  if (row.status === "running") {
    return row.job_id ? (
      <JobProgress jobId={row.job_id} onDone={onJobDone} stages={REVIEW_STAGES} title={`Reviewing: ${row.title}`} />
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
        <ErrorNote error={new Error(row.error ?? "the review failed")} />
        <DeleteButton repoId={repoId} reviewId={reviewId} onDeleted={onDeleted} onError={setError} />
        <ErrorNote error={error} />
      </Card>
    );
  }

  const out = row.output as unknown as ReviewOutput;
  const tri = triage ?? (row.triage as Triage);
  const m = row.metrics as { elapsed_ms?: number; prompt_tokens?: number; completion_tokens?: number; llm_calls?: number };
  const statusOf = (f: Finding): TriageStatus => tri[f.id]?.status ?? "open";
  const shown = out.findings.filter(
    (f) =>
      (sev === "all" || f.severity === sev) &&
      (role === "all" || f.reviewers.includes(role)) &&
      (status === "all" || statusOf(f) === status),
  );
  const v = VERDICT[out.verdict];
  const showEvidence = (n: number) => {
    setEvidence(n);
    requestAnimationFrame(() => document.getElementById(`evidence-${n}`)?.scrollIntoView({ block: "nearest" }));
  };
  const accepted = Object.values(tri).filter((t) => t.status === "accepted").length;
  const rejected = Object.values(tri).filter((t) => t.status === "rejected").length;

  async function decide(fid: string, value: TriageStatus, note?: string) {
    setError(undefined);
    const prev = tri;
    setTriage({ ...prev, [fid]: { status: value, ...(note ? { note } : {}) } });
    try {
      setTriage(await reviewsApi.triage(repoId, reviewId, fid, value, note));
      onChanged();
    } catch (e) {
      setTriage(prev);
      setError(e as Error);
    }
  }

  const tokens = (m.prompt_tokens ?? 0) + (m.completion_tokens ?? 0);
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h2 className="text-xl font-semibold tracking-tight">{row.title}</h2>
          <p className="mt-1 text-xs text-muted">
            {new Date(row.created_at).toLocaleString()} · {row.model ?? ""} · prompt {out.prompt_version}
            {out.commit_sha && ` · commit ${out.commit_sha.slice(0, 10)}`}
            {out.target.kind === "plan" && out.target.plan_id && (
              <>
                {" · "}
                <Link href={`/repos/${repoId}/requirements?plan=${out.target.plan_id}`} className="text-accent hover:underline">
                  the plan
                </Link>
              </>
            )}
          </p>
        </div>
        <div className="flex flex-wrap gap-2 print:hidden">
          <a
            href={reviewsApi.markdownUrl(repoId, reviewId)}
            title="Rejected findings are left out"
            className="rounded-md border border-line px-3 py-1.5 text-sm hover:bg-foreground/5"
          >
            Export Markdown
          </a>
          <button onClick={() => window.print()} className="rounded-md border border-line px-3 py-1.5 text-sm hover:bg-foreground/5">
            Print / PDF
          </button>
          <DeleteButton repoId={repoId} reviewId={reviewId} onDeleted={onDeleted} onError={setError} />
        </div>
      </div>
      <ErrorNote error={error} />

      <div className="grid grid-cols-2 gap-4 rounded-lg border border-line p-4 sm:grid-cols-3 xl:grid-cols-6">
        <Stat label="Verdict" value={<Badge tone={v.tone}>{v.label}</Badge>} />
        {SEVERITIES.map((s) => (
          <Stat key={s} label={s[0].toUpperCase() + s.slice(1)} value={out.stats.by_severity[s] ?? 0} />
        ))}
        <Stat label="Time" value={m.elapsed_ms ? `${Math.round(m.elapsed_ms / 1000)} s` : "–"} />
      </div>

      <Card title="Summary">
        <p className="whitespace-pre-wrap text-sm">{out.summary}</p>
        <p className="mt-3 text-xs text-muted">
          {out.stats.findings} findings: {out.stats.llm} from reviewers, {out.stats.static_backfill} from static checks no
          reviewer confirmed or dismissed; {out.stats.multi_reviewer} raised by more than one reviewer
          {out.stats.conflicts > 0 && `, ${out.stats.conflicts} with disagreeing severities`}. Triage: {accepted} accepted,{" "}
          {rejected} rejected. {m.llm_calls ?? 0} LLM calls, {tokens.toLocaleString()} tokens.
        </p>
        <details className="mt-2 text-xs text-muted">
          <summary className="cursor-pointer">Target</summary>
          <p className="mt-1 whitespace-pre-wrap">{out.target.description}</p>
        </details>
      </Card>

      <Card title={`Findings (${shown.length} of ${out.findings.length})`}>
        <div className="mb-4 flex flex-wrap items-center gap-x-4 gap-y-2 text-xs print:hidden">
          <Filter label="Severity" value={sev} options={["all", ...SEVERITIES]} onChange={setSev} />
          <Filter label="Reviewer" value={role} options={["all", ...ROLES]} onChange={setRole} />
          <Filter label="Triage" value={status} options={TRIAGE_FILTERS} onChange={setStatus} />
        </div>
        <ol className="space-y-3">
          {shown.map((f) => (
            <FindingRow
              key={f.id}
              f={f}
              repoId={repoId}
              status={statusOf(f)}
              note={tri[f.id]?.note}
              onDecide={(s, note) => decide(f.id, s, note)}
              onCite={showEvidence}
              max={out.evidence.length}
            />
          ))}
          {shown.length === 0 && <li className="text-sm text-muted">No findings match the filters.</li>}
        </ol>
      </Card>

      {out.dismissed.length > 0 && (
        <Card title={`Dismissed static candidates (${out.dismissed.length})`}>
          <p className="mb-2 text-xs text-muted">Static checks the reviewers judged to be false positives, with their reasons.</p>
          <ul className="space-y-1 text-sm">
            {out.dismissed.map((d) => (
              <li key={d.key}>
                <span className="font-medium">{d.title}</span>{" "}
                {d.path && <Loc repoId={repoId} path={d.path} line={d.line} />}{" "}
                <span className="text-muted">
                  ({d.reviewer}): {d.reason}
                </span>
              </li>
            ))}
          </ul>
        </Card>
      )}

      <Card title="Reviewers">
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-muted">
              <tr>
                <th className="py-1 pr-3 font-medium">Reviewer</th>
                <th className="py-1 pr-3 text-right font-medium">Candidates</th>
                <th className="py-1 pr-3 text-right font-medium">Findings</th>
                <th className="py-1 pr-3 text-right font-medium">Dismissed</th>
                <th className="py-1 pr-3 text-right font-medium">Tool calls</th>
                <th className="py-1 text-right font-medium">Time</th>
              </tr>
            </thead>
            <tbody>
              {ROLES.filter((r) => out.reviewers[r]).map((r) => {
                const s = out.reviewers[r]!;
                return (
                  <tr key={r} className="border-t border-line">
                    <td className="py-1.5 pr-3">{r}</td>
                    <td className="py-1.5 pr-3 text-right tabular-nums">{s.candidates}</td>
                    <td className="py-1.5 pr-3 text-right tabular-nums">{s.findings}</td>
                    <td className="py-1.5 pr-3 text-right tabular-nums">{s.dismissed}</td>
                    <td className="py-1.5 pr-3 text-right tabular-nums">{s.tool_calls}</td>
                    <td className="py-1.5 text-right tabular-nums">{Math.round(s.elapsed_ms / 1000)} s</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        {out.warnings.length > 0 && (
          <details className="mt-3 text-xs text-muted">
            <summary className="cursor-pointer">{out.warnings.length} pipeline notes</summary>
            <ul className="mt-1 list-disc pl-5">
              {out.warnings.map((w, i) => (
                <li key={i}>{w}</li>
              ))}
            </ul>
          </details>
        )}
      </Card>

      <Card title={`Evidence (${out.evidence.length})`} className="print:hidden">
        <p className="mb-2 text-xs text-muted">What the findings cite. Citation chips above open the matching item.</p>
        <EvidenceList repoId={repoId} items={out.evidence} active={evidence} onToggle={(n) => setEvidence(evidence === n ? null : n)} />
        <Trace trace={out.trace} />
      </Card>
    </div>
  );
}

function Filter<T extends string>({ label, value, options, onChange }: {
  label: string;
  value: T;
  options: readonly T[];
  onChange: (v: T) => void;
}) {
  return (
    <span className="flex items-center gap-1">
      <span className="text-muted">{label}</span>
      {options.map((o) => (
        <button
          key={o}
          onClick={() => onChange(o)}
          aria-pressed={value === o}
          className={`rounded px-1.5 py-0.5 ${value === o ? "bg-accent/15 font-medium text-accent" : "text-muted hover:text-foreground"}`}
        >
          {o}
        </button>
      ))}
    </span>
  );
}

function Loc({ repoId, path, line }: { repoId: number; path: string; line: number | null }) {
  const isFile = /\.[A-Za-z0-9]+$/.test(path);
  const text = `${path}${line ? `:${line}` : ""}`;
  return isFile ? (
    <Link href={`/repos/${repoId}?path=${encodeURIComponent(path)}`} className="font-mono text-xs text-accent hover:underline">
      {text}
    </Link>
  ) : (
    <span className="font-mono text-xs">{text}</span>
  );
}

function FindingRow({ f, repoId, status, note, onDecide, onCite, max }: {
  f: Finding;
  repoId: number;
  status: TriageStatus;
  note?: string;
  onDecide: (s: TriageStatus, note?: string) => void;
  onCite: (n: number) => void;
  max: number;
}) {
  const [draft, setDraft] = useState(note ?? "");
  const [editing, setEditing] = useState(false);
  const rejected = status === "rejected";
  const votes = Object.entries(f.severity_votes);
  return (
    <li className={`rounded-md border p-3 ${status === "accepted" ? "border-ok/50" : "border-line"} ${rejected ? "opacity-60" : ""}`}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-xs text-muted">{f.id}</span>
        <Badge tone={SEV_TONE[f.severity]}>{f.severity}</Badge>
        <span className={`font-medium ${rejected ? "line-through" : ""}`}>{f.title}</span>
      </div>
      <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-muted">
        <Badge>{f.category.replace(/_/g, " ")}</Badge>
        {f.path ? <Loc repoId={repoId} path={f.path} line={f.line} /> : <span>repository</span>}
        <span>
          {f.reviewers.join(", ")} · {ORIGIN_LABEL[f.origin]} · confidence {f.confidence}
        </span>
        {f.conflict && (
          <Badge tone="warn">
            <span title={votes.map(([r, s]) => `${r}: ${s}`).join(", ")}>severity disputed</span>
          </Badge>
        )}
        <span className="ml-auto">
          {f.evidence.map((n) => (
            <Chip key={n} n={n} onCite={onCite} invalid={n < 1 || n > max} />
          ))}
        </span>
      </div>
      {f.description && <p className="mt-2 whitespace-pre-wrap text-sm">{f.description}</p>}
      {f.recommendation && (
        <p className="mt-1 text-sm">
          <span className="font-medium">Recommendation: </span>
          {f.recommendation}
        </p>
      )}
      {note && !editing && <p className="mt-1 text-xs text-muted">Note: {note}</p>}
      <div className="mt-2 flex flex-wrap items-center gap-2 text-xs print:hidden">
        <TriageButton active={status === "accepted"} tone="ok" onClick={() => onDecide(status === "accepted" ? "open" : "accepted", note)}>
          {status === "accepted" ? "Accepted" : "Accept"}
        </TriageButton>
        <TriageButton active={rejected} tone="bad" onClick={() => onDecide(rejected ? "open" : "rejected", note)}>
          {rejected ? "Rejected" : "Reject"}
        </TriageButton>
        <button onClick={() => setEditing(!editing)} className="text-muted hover:text-foreground">
          {note ? "Edit note" : "Add note"}
        </button>
      </div>
      {editing && (
        <form
          className="mt-2 flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            onDecide(status, draft.trim() || undefined);
            setEditing(false);
          }}
        >
          <input
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            maxLength={2000}
            placeholder="Why accepted or rejected"
            className="min-w-0 flex-1 rounded-md border border-line bg-background px-2 py-1 text-sm"
          />
          <button type="submit" className="rounded-md border border-line px-2 py-1 text-xs hover:bg-foreground/5">
            Save
          </button>
        </form>
      )}
    </li>
  );
}

function TriageButton({ active, tone, onClick, children }: {
  active: boolean;
  tone: "ok" | "bad";
  onClick: () => void;
  children: React.ReactNode;
}) {
  const on = tone === "ok" ? "border-ok bg-ok/15 text-ok" : "border-bad bg-bad/15 text-bad";
  return (
    <button onClick={onClick} aria-pressed={active} className={`rounded-md border px-2 py-0.5 ${active ? on : "border-line hover:bg-foreground/5"}`}>
      {children}
    </button>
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
            {String(t.role)} · {String(t.name)}({JSON.stringify(t.args).slice(0, 140)})
          </li>
        ))}
      </ol>
    </details>
  );
}

function DeleteButton({ repoId, reviewId, onDeleted, onError }: {
  repoId: number;
  reviewId: number;
  onDeleted: () => void;
  onError: (e: Error) => void;
}) {
  return (
    <button
      onClick={async () => {
        if (!confirm("Delete this review?")) return;
        try {
          await reviewsApi.remove(repoId, reviewId);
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
