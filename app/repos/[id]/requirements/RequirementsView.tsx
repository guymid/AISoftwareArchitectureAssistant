"use client";

import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useState } from "react";
import { Badge, Card, ErrorNote, statusTone } from "@/app/_components/ui";
import { api } from "@/lib/api/client";
import { requirementsApi, type PlanSummary } from "@/lib/api/requirements";
import { useAsync } from "@/lib/hooks";
import { PlanDetail } from "./PlanDetail";

export function RequirementsView({ id }: { id: number }) {
  const repo = useAsync(() => api.getRepo(id), [id]);
  const plans = useAsync(() => requirementsApi.list(id), [id]);
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const selected = Number(params.get("plan")) || plans.data?.[0]?.id;
  const reloadPlans = plans.reload;

  const select = useCallback(
    (planId: number | undefined) => router.replace(planId ? `${pathname}?plan=${planId}` : pathname, { scroll: false }),
    [router, pathname],
  );

  if (repo.error) return <ErrorNote error={repo.error} />;
  if (!repo.data) return <p className="text-sm text-muted">Loading…</p>;
  const ready = repo.data.current_snapshot_id != null;

  return (
    <div className="space-y-6">
      <div>
        <Link href={`/repos/${id}`} className="text-xs text-muted hover:text-foreground print:hidden">
          ← {repo.data.name}
        </Link>
        <h1 className="text-2xl font-semibold tracking-tight">Requirements: {repo.data.name}</h1>
        <p className="mt-1 text-sm text-muted">
          Turn a business requirement or user story into an implementation plan for this codebase. The plan is
          checked against the index: every file and symbol it names is verified.
        </p>
      </div>
      <div className="grid gap-6 lg:grid-cols-[22rem_minmax(0,1fr)]">
        <div className="space-y-6 print:hidden">
          {ready ? (
            <NewRequirement
              id={id}
              onStarted={(planId) => {
                reloadPlans();
                select(planId);
              }}
            />
          ) : (
            <p className="text-sm text-muted">Index the repository first.</p>
          )}
          <Card title="Plans">
            <ErrorNote error={plans.error} />
            {plans.data?.length === 0 && <p className="text-sm text-muted">No plans yet.</p>}
            <ul className="space-y-1">
              {plans.data?.map((p) => (
                <PlanItem key={p.id} p={p} active={p.id === selected} onSelect={() => select(p.id)} />
              ))}
            </ul>
          </Card>
        </div>
        <div className="min-w-0">
          {selected ? (
            <PlanDetail
              key={selected}
              repoId={id}
              planId={selected}
              onChanged={reloadPlans}
              onDeleted={() => {
                reloadPlans();
                select(undefined);
              }}
            />
          ) : (
            <p className="text-sm text-muted">Describe a requirement to get a plan.</p>
          )}
        </div>
      </div>
    </div>
  );
}

function PlanItem({ p, active, onSelect }: { p: PlanSummary; active: boolean; onSelect: () => void }) {
  const s = p.stats as { tasks?: number; total_hours?: number; passed?: boolean; done_tasks?: number };
  return (
    <li>
      <button
        onClick={onSelect}
        className={`w-full rounded-md border px-3 py-2 text-left text-sm ${active ? "border-accent" : "border-line hover:bg-foreground/5"}`}
      >
        <div className="flex items-baseline justify-between gap-2">
          <span className="truncate font-medium">{p.title}</span>
          <Badge tone={statusTone(p.status)}>{p.status}</Badge>
        </div>
        <div className="mt-0.5 text-xs text-muted">
          {new Date(p.created_at).toLocaleString()}
          {p.status === "done" && s.tasks != null && ` · ${s.done_tasks ?? 0}/${s.tasks} tasks · ${s.total_hours ?? 0} h`}
          {p.status === "done" && s.passed === false && " · review issues"}
        </div>
      </button>
    </li>
  );
}

function NewRequirement({ id, onStarted }: { id: number; onStarted: (planId: number) => void }) {
  const [mode, setMode] = useState<"text" | "issue">("text");
  const [text, setText] = useState("");
  const [issueUrl, setIssueUrl] = useState("");
  const [title, setTitle] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Error>();
  const ok = mode === "text" ? text.trim().length > 10 : /^https:\/\/github\.com\/[^/]+\/[^/]+\/issues\/\d+\/?$/.test(issueUrl.trim());

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(undefined);
    try {
      const started = await requirementsApi.start(id, {
        text: mode === "text" ? text : null,
        issue_url: mode === "issue" ? issueUrl.trim() : null,
        title: title.trim() || null,
      });
      setText("");
      setIssueUrl("");
      setTitle("");
      onStarted(started.plan_id);
    } catch (err) {
      setError(err as Error);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card title="New requirement">
      <form onSubmit={submit} className="space-y-3">
        <div className="flex gap-1 text-xs" role="tablist">
          {(["text", "issue"] as const).map((m) => (
            <button
              key={m}
              type="button"
              role="tab"
              aria-selected={mode === m}
              onClick={() => setMode(m)}
              className={`rounded px-2 py-1 ${mode === m ? "bg-accent/15 font-medium text-accent" : "text-muted hover:text-foreground"}`}
            >
              {m === "text" ? "Write it" : "GitHub issue"}
            </button>
          ))}
        </div>
        {mode === "text" ? (
          <textarea
            value={text}
            onChange={(e) => setText(e.target.value)}
            rows={8}
            maxLength={20000}
            placeholder="As a customer I want to cancel an open order through the API, so that…"
            className="w-full rounded-md border border-line bg-background px-3 py-2 text-sm"
          />
        ) : (
          <input
            value={issueUrl}
            onChange={(e) => setIssueUrl(e.target.value)}
            placeholder="https://github.com/OWNER/REPO/issues/123"
            className="w-full rounded-md border border-line bg-background px-3 py-2 text-sm"
          />
        )}
        <input
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          maxLength={200}
          placeholder="Title (optional)"
          className="w-full rounded-md border border-line bg-background px-3 py-2 text-sm"
        />
        <ErrorNote error={error} />
        <button
          type="submit"
          disabled={!ok || busy}
          className="w-full rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50"
        >
          {busy ? "Starting…" : "Analyse and plan"}
        </button>
        <p className="text-xs text-muted">Runs on the local model; expect a few minutes.</p>
      </form>
    </Card>
  );
}
