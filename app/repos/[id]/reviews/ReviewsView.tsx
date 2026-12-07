"use client";

import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useState } from "react";
import { Badge, Card, ErrorNote, statusTone } from "@/app/_components/ui";
import { api } from "@/lib/api/client";
import { requirementsApi } from "@/lib/api/requirements";
import { ROLES, reviewsApi, type ReviewSummary, type Role } from "@/lib/api/reviews";
import { useAsync } from "@/lib/hooks";
import { ReviewDetail, VERDICT } from "./ReviewDetail";

type TargetKind = "snapshot" | "plan" | "diff";

export function ReviewsView({ id }: { id: number }) {
  const repo = useAsync(() => api.getRepo(id), [id]);
  const reviews = useAsync(() => reviewsApi.list(id), [id]);
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const selected = Number(params.get("review")) || reviews.data?.[0]?.id;
  const planParam = Number(params.get("plan")) || undefined;
  const reloadReviews = reviews.reload;

  const select = useCallback(
    (reviewId: number | undefined) =>
      router.replace(reviewId ? `${pathname}?review=${reviewId}` : pathname, { scroll: false }),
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
        <h1 className="text-2xl font-semibold tracking-tight">Review: {repo.data.name}</h1>
        <p className="mt-1 text-sm text-muted">
          Three reviewers (architecture, security, feasibility) check the code in parallel, starting from what the
          static checks found; a synthesizer merges and ranks their findings. Accept or reject each finding: rejected
          ones are left out of the export.
        </p>
      </div>
      <div className="grid gap-6 lg:grid-cols-[22rem_minmax(0,1fr)]">
        <div className="space-y-6 print:hidden">
          {ready ? (
            <NewReview
              key={planParam ?? 0}
              id={id}
              initialPlan={planParam}
              onStarted={(reviewId) => {
                reloadReviews();
                select(reviewId);
              }}
            />
          ) : (
            <p className="text-sm text-muted">Index the repository first.</p>
          )}
          <Card title="Reviews">
            <ErrorNote error={reviews.error} />
            {reviews.data?.length === 0 && <p className="text-sm text-muted">No reviews yet.</p>}
            <ul className="space-y-1">
              {reviews.data?.map((r) => (
                <ReviewItem key={r.id} r={r} active={r.id === selected && !planParam} onSelect={() => select(r.id)} />
              ))}
            </ul>
          </Card>
        </div>
        <div className="min-w-0">
          {selected && !planParam ? (
            <ReviewDetail
              key={selected}
              repoId={id}
              reviewId={selected}
              onChanged={reloadReviews}
              onDeleted={() => {
                reloadReviews();
                select(undefined);
              }}
            />
          ) : (
            <p className="text-sm text-muted">Choose what to review and start.</p>
          )}
        </div>
      </div>
    </div>
  );
}

function ReviewItem({ r, active, onSelect }: { r: ReviewSummary; active: boolean; onSelect: () => void }) {
  const s = r.stats as { findings?: number; verdict?: keyof typeof VERDICT; by_severity?: Record<string, number> };
  const v = s.verdict ? VERDICT[s.verdict] : undefined;
  const serious = (s.by_severity?.critical ?? 0) + (s.by_severity?.high ?? 0);
  return (
    <li>
      <button
        onClick={onSelect}
        className={`w-full rounded-md border px-3 py-2 text-left text-sm ${active ? "border-accent" : "border-line hover:bg-foreground/5"}`}
      >
        <div className="flex items-baseline justify-between gap-2">
          <span className="truncate font-medium">{r.title}</span>
          {r.status === "done" && v ? <Badge tone={v.tone}>{v.short}</Badge> : <Badge tone={statusTone(r.status)}>{r.status}</Badge>}
        </div>
        <div className="mt-0.5 text-xs text-muted">
          {new Date(r.created_at).toLocaleString()}
          {r.status === "done" && s.findings != null && ` · ${s.findings} findings`}
          {r.status === "done" && serious > 0 && ` · ${serious} critical/high`}
        </div>
      </button>
    </li>
  );
}

function NewReview({ id, initialPlan, onStarted }: { id: number; initialPlan?: number; onStarted: (reviewId: number) => void }) {
  const [kind, setKind] = useState<TargetKind>(initialPlan ? "plan" : "snapshot");
  const [planId, setPlanId] = useState<number | undefined>(initialPlan);
  const [base, setBase] = useState("");
  const [head, setHead] = useState("HEAD");
  const [roles, setRoles] = useState<Role[]>([...ROLES]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Error>();
  const plans = useAsync(() => requirementsApi.list(id), [id]);
  const donePlans = (plans.data ?? []).filter((p) => p.status === "done");
  const ok = roles.length > 0 && (kind === "snapshot" || (kind === "plan" && planId) || (kind === "diff" && base.trim()));

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(undefined);
    try {
      const started = await reviewsApi.start(id, {
        target: kind,
        plan_id: kind === "plan" ? (planId ?? null) : null,
        base: kind === "diff" ? base.trim() : null,
        head: kind === "diff" ? head.trim() || "HEAD" : null,
        reviewers: roles.length === ROLES.length ? null : roles,
      });
      onStarted(started.review_id);
    } catch (err) {
      setError(err as Error);
    } finally {
      setBusy(false);
    }
  }

  const input = "w-full rounded-md border border-line bg-background px-3 py-2 text-sm";
  return (
    <Card title="New review">
      <form onSubmit={submit} className="space-y-3">
        <div className="flex gap-1 text-xs" role="tablist">
          {(["snapshot", "plan", "diff"] as const).map((k) => (
            <button
              key={k}
              type="button"
              role="tab"
              aria-selected={kind === k}
              onClick={() => setKind(k)}
              className={`rounded px-2 py-1 ${kind === k ? "bg-accent/15 font-medium text-accent" : "text-muted hover:text-foreground"}`}
            >
              {k === "snapshot" ? "Whole repository" : k === "plan" ? "Requirements plan" : "Git diff"}
            </button>
          ))}
        </div>
        {kind === "snapshot" && <p className="text-xs text-muted">Reviews the indexed snapshot.</p>}
        {kind === "plan" && (
          <label className="block text-xs text-muted">
            Plan
            <select value={planId ?? ""} onChange={(e) => setPlanId(Number(e.target.value) || undefined)} className={`mt-1 ${input}`}>
              <option value="">Choose a finished plan…</option>
              {donePlans.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.title}
                </option>
              ))}
            </select>
            {plans.data && donePlans.length === 0 && <span className="mt-1 block">No finished plans yet.</span>}
          </label>
        )}
        {kind === "diff" && (
          <div className="grid grid-cols-2 gap-2">
            <label className="text-xs text-muted">
              Base
              <input value={base} onChange={(e) => setBase(e.target.value)} placeholder="main" maxLength={200} className={`mt-1 ${input}`} />
            </label>
            <label className="text-xs text-muted">
              Head
              <input value={head} onChange={(e) => setHead(e.target.value)} placeholder="HEAD" maxLength={200} className={`mt-1 ${input}`} />
            </label>
            <p className="col-span-2 text-xs text-muted">
              Branch, tag or commit in the indexed checkout. Head <code>WORKTREE</code> reviews uncommitted changes. Only
              added lines are scanned.
            </p>
          </div>
        )}
        <fieldset className="text-xs">
          <legend className="text-muted">Reviewers</legend>
          <div className="mt-1 flex flex-wrap gap-3">
            {ROLES.map((r) => (
              <label key={r} className="flex items-center gap-1.5">
                <input
                  type="checkbox"
                  checked={roles.includes(r)}
                  onChange={(e) => setRoles(e.target.checked ? ROLES.filter((x) => x === r || roles.includes(x)) : roles.filter((x) => x !== r))}
                  className="accent-[var(--color-accent)]"
                />
                {r}
              </label>
            ))}
          </div>
        </fieldset>
        <ErrorNote error={error} />
        <button type="submit" disabled={!ok || busy} className="w-full rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50">
          {busy ? "Starting…" : "Start review"}
        </button>
        <p className="text-xs text-muted">Runs on the local model; expect several minutes.</p>
      </form>
    </Card>
  );
}
