"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { useCallback, useState } from "react";
import { Badge, Card, ErrorNote, Stat } from "@/app/_components/ui";
import { analysisApi, type AnalysisRow, type Facts, type Report } from "@/lib/api/analysis";
import { api } from "@/lib/api/client";
import { useAsync } from "@/lib/hooks";
import { JobProgress } from "../JobProgress";
import { Chip, Cited, EvidenceList } from "./Evidence";
import { FindingsPanel, MetricsPanel } from "./Findings";
import { Mermaid } from "./Mermaid";
import { RulesPanel } from "./RulesPanel";

// React Flow measures the DOM: render it only in the browser, and only when its tab is opened
const DependencyGraph = dynamic(() => import("./DependencyGraph"), {
  ssr: false,
  loading: () => <p className="text-sm text-muted">Loading graph…</p>,
});

const TABS = ["Overview", "Diagrams", "Dependency graph", "Metrics", "Findings", "Rules"] as const;
type Tab = (typeof TABS)[number];
const ANALYSIS_STAGES = ["load_facts", "analyze", "c4", "done"];

export function ArchitectureView({ id }: { id: number }) {
  const repo = useAsync(() => api.getRepo(id), [id]);
  const snap = repo.data?.current_snapshot_id;
  const facts = useAsync(() => (snap ? analysisApi.facts(id) : Promise.resolve(undefined)), [id, snap]);
  const analysis = useAsync(() => (snap ? analysisApi.latest(id) : Promise.resolve(null)), [id, snap]);
  const rules = useAsync(() => analysisApi.rules(id), [id]);
  const [tab, setTab] = useState<Tab>("Overview");
  const [jobId, setJobId] = useState<number>();
  const [startError, setStartError] = useState<Error>();
  const reloadAnalysis = analysis.reload;
  const onJobDone = useCallback(() => {
    setJobId(undefined);
    reloadAnalysis();
  }, [reloadAnalysis]);

  async function start() {
    setStartError(undefined);
    try {
      setJobId((await analysisApi.start(id)).job_id);
    } catch (e) {
      setStartError(e as Error);
    }
  }

  if (repo.error) return <ErrorNote error={repo.error} />;
  if (!repo.data) return <p className="text-sm text-muted">Loading…</p>;
  if (!snap) return <p className="text-sm text-muted">This repository has not been indexed yet.</p>;

  const f = facts.data;
  const row = analysis.data;
  const activeJob = jobId ?? (row?.status === "running" ? (row.job_id ?? undefined) : undefined);
  const report = row?.status === "done" ? (row.output as Report) : undefined;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <Link href={`/repos/${id}`} className="text-xs text-muted hover:text-foreground print:hidden">
            ← {repo.data.name}
          </Link>
          <h1 className="text-2xl font-semibold tracking-tight">Architecture: {repo.data.name}</h1>
          <p className="mt-1 text-xs text-muted">
            {f?.commit_sha ? `commit ${f.commit_sha.slice(0, 10)}` : "working tree"}
            {row?.status === "done" && ` · AI analysis ${new Date(row.created_at).toLocaleString()} · ${row.model ?? ""}`}
          </p>
        </div>
        <div className="flex gap-2 print:hidden">
          <button
            onClick={start}
            disabled={activeJob != null}
            className="rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50"
          >
            {report ? "Re-run AI analysis" : "Run AI analysis"}
          </button>
          <a href={analysisApi.reportUrl(id)} className="rounded-md border border-line px-3 py-1.5 text-sm hover:bg-foreground/5">
            Export Markdown
          </a>
          <button onClick={() => window.print()} className="rounded-md border border-line px-3 py-1.5 text-sm hover:bg-foreground/5">
            Print / PDF
          </button>
        </div>
      </div>

      <ErrorNote error={startError ?? facts.error ?? analysis.error} />
      {activeJob != null && (
        <JobProgress jobId={activeJob} onDone={onJobDone} stages={ANALYSIS_STAGES} title={`AI analysis (job #${activeJob})`} />
      )}
      {row?.status === "failed" && <ErrorNote error={new Error(`The last AI analysis failed: ${row.error}`)} />}

      {!f ? (
        <p className="text-sm text-muted">Computing static facts…</p>
      ) : (
        <>
          <Headline facts={f} />
          <div className="flex flex-wrap gap-1 border-b border-line print:hidden">
            {TABS.map((t) => (
              <button
                key={t}
                onClick={() => setTab(t)}
                className={`-mb-px border-b-2 px-3 py-2 text-sm ${tab === t ? "border-accent font-medium" : "border-transparent text-muted hover:text-foreground"}`}
              >
                {t}
              </button>
            ))}
          </div>
          {tab === "Overview" && <Overview repoId={id} report={report} row={row} />}
          {tab === "Diagrams" && <Diagrams report={report} />}
          {tab === "Dependency graph" && (
            <Card title="Module dependencies">
              <DependencyGraph modules={f.modules} edges={f.module_edges} />
            </Card>
          )}
          {tab === "Metrics" && <MetricsPanel facts={f} />}
          {tab === "Findings" && <FindingsPanel repoId={id} facts={f} />}
          {tab === "Rules" && (
            <RulesPanel
              repoId={id}
              rules={rules.data ?? []}
              results={f.rules}
              onChange={() => {
                rules.reload();
                facts.reload();
              }}
            />
          )}
        </>
      )}
    </div>
  );
}

function Headline({ facts }: { facts: Facts }) {
  const failing = facts.rules.filter((r) => !r.passed).length;
  return (
    <Card>
      <div className="grid grid-cols-2 gap-4 sm:grid-cols-4 lg:grid-cols-8">
        <Stat label="Code files" value={facts.summary.code_files} />
        <Stat label="Lines" value={facts.summary.lines.toLocaleString()} />
        <Stat label="Modules" value={facts.summary.modules} />
        <Stat label="Module cycles" value={<Tone n={facts.cycles.modules.length} />} />
        <Stat label="Layer violations" value={<Tone n={facts.layers.violation_count} />} />
        <Stat label="God classes" value={<Tone n={facts.god_classes.length} />} />
        <Stat label="Rules failing" value={<Tone n={failing} />} />
        <Stat label="Hotspots" value={facts.hotspots.available ? facts.hotspots.items.length : "–"} />
      </div>
    </Card>
  );
}

function Tone({ n }: { n: number }) {
  return <span className={n ? "text-bad" : "text-ok"}>{n}</span>;
}

const CONF_TONE = { high: "ok", medium: "warn", low: "neutral" } as const;
const SEV_TONE = { high: "bad", medium: "warn", low: "neutral" } as const;

function Overview({ repoId, report, row }: { repoId: number; report?: Report; row: AnalysisRow | null | undefined }) {
  const [active, setActive] = useState<number | null>(null);
  if (!report) {
    return (
      <Card>
        <p className="text-sm text-muted">
          {row?.status === "running"
            ? "The AI analysis is running…"
            : "No AI analysis yet. The static facts (metrics, findings, rules) are ready in the other tabs; run the AI analysis to identify patterns, explain problems and draw C4 diagrams."}
        </p>
      </Card>
    );
  }
  const n = report.evidence.length;
  const cite = (k: number) => {
    setActive(k);
    requestAnimationFrame(() => document.getElementById(`evidence-${k}`)?.scrollIntoView({ block: "nearest", behavior: "smooth" }));
  };
  const present = report.patterns.filter((p) => p.present);
  const absent = report.patterns.filter((p) => !p.present);
  return (
    <div className="grid gap-4 xl:grid-cols-[1fr_380px]">
      <div className="space-y-4">
        <Card title="Summary">
          <p className="text-sm leading-relaxed">
            <Cited text={report.summary || "(no summary)"} onCite={cite} max={n} />
          </p>
          {report.warnings.length > 0 && (
            <ul className="mt-3 space-y-0.5 text-xs text-warn">
              {report.warnings.map((w) => (
                <li key={w}>⚠ {w}</li>
              ))}
            </ul>
          )}
        </Card>
        <Card title={`Patterns (${present.length} identified)`}>
          <ul className="space-y-3">
            {present.map((p) => (
              <li key={p.name}>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">{p.name.replaceAll("_", " ")}</span>
                  {p.confidence && <Badge tone={CONF_TONE[p.confidence]}>{p.confidence} confidence</Badge>}
                  {p.evidence.map((k) => (
                    <Chip key={k} n={k} onCite={cite} />
                  ))}
                </div>
                <p className="mt-0.5 text-sm text-muted">
                  <Cited text={p.rationale} onCite={cite} max={n} />
                  {p.note && <span className="ml-1 text-warn">({p.note})</span>}
                </p>
              </li>
            ))}
          </ul>
          {absent.length > 0 && (
            <p className="mt-4 text-xs text-muted">
              Assessed as not present: {absent.map((p) => p.name.replaceAll("_", " ") + (p.note ? "*" : "")).join(", ")}
              {absent.some((p) => p.note) && " (* not assessed by the model)"}
            </p>
          )}
        </Card>
        <Card title={`Design problems (${report.problems.length})`}>
          <ol className="space-y-4">
            {report.problems.map((p, i) => (
              <li key={i}>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">
                    {i + 1}. {p.title}
                  </span>
                  <Badge tone={SEV_TONE[p.severity]}>{p.severity}</Badge>
                  <Badge>{p.category.replaceAll("_", " ")}</Badge>
                  {p.origin === "static" && <Badge>static analysis</Badge>}
                  {p.evidence.map((k) => (
                    <Chip key={k} n={k} onCite={cite} />
                  ))}
                </div>
                <dl className="mt-1 grid gap-x-3 gap-y-0.5 text-sm sm:grid-cols-[110px_1fr]">
                  {p.metrics && (
                    <>
                      <dt className="text-muted">Measured</dt>
                      <dd className="font-mono text-xs leading-5">{p.metrics}</dd>
                    </>
                  )}
                  {p.impact && (
                    <>
                      <dt className="text-muted">Impact</dt>
                      <dd>
                        <Cited text={p.impact} onCite={cite} max={n} />
                      </dd>
                    </>
                  )}
                  {p.refactoring && (
                    <>
                      <dt className="text-muted">Refactoring</dt>
                      <dd>
                        <Cited text={p.refactoring} onCite={cite} max={n} />
                      </dd>
                    </>
                  )}
                </dl>
              </li>
            ))}
          </ol>
        </Card>
      </div>
      <Card title={`Evidence (${n})`} className="self-start xl:sticky xl:top-4 xl:max-h-[90vh] xl:overflow-auto">
        <EvidenceList repoId={repoId} items={report.evidence} active={active} onToggle={(k) => setActive(active === k ? null : k)} />
      </Card>
    </div>
  );
}

function Diagrams({ report }: { report?: Report }) {
  if (!report) {
    return (
      <Card>
        <p className="text-sm text-muted">Run the AI analysis to generate C4 diagrams. The dependency graph tab works without it.</p>
      </Card>
    );
  }
  const d = report.diagrams;
  const problems = Object.entries(d.validation ?? {});
  return (
    <div className="space-y-4">
      {problems.length > 0 && (
        <ErrorNote error={new Error(`Diagram validation: ${problems.map(([k, v]) => `${k}: ${v.join("; ")}`).join(" | ")}`)} />
      )}
      <p className="text-xs text-muted">
        The model proposes the C4 structure (people, external systems, containers); the Mermaid code is generated and
        validated by the backend. Component views are derived from the module graph.
      </p>
      <Card title="System context (C4 level 1)">
        <Mermaid code={d.context} />
      </Card>
      <Card title="Containers (C4 level 2)">
        <Mermaid code={d.container} />
      </Card>
      {d.components.map((c) => (
        <Card key={c.container} title={`Components: ${c.container} (C4 level 3)`}>
          <Mermaid code={c.code} />
        </Card>
      ))}
      <Card title="Module dependencies (red = cycle)">
        <Mermaid code={d.modules} />
      </Card>
    </div>
  );
}
