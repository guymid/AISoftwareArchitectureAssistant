"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import { Badge, Card, ErrorNote, Stat } from "@/app/_components/ui";
import {
  evalsApi,
  fmtMetric,
  KIND_LABEL,
  KIND_METRICS,
  KINDS,
  runDate,
  shortModel,
  type EvalMetric,
  type EvalOverview,
  type EvalRun,
  type Kind,
} from "@/lib/api/evals";
import { useAsync } from "@/lib/hooks";
import { TrendChart } from "./TrendChart";

/** Headline metrics per kind for the "latest" tiles (a subset of KIND_METRICS). */
const HEADLINE: Record<Kind, string[]> = {
  answers: ["key_fact_recall", "cites_expected_file", "latency_p50_ms"],
  retrieval: ["ndcg@8", "recall@5", "retrieval_p50_ms"],
  architecture: ["pattern_recall", "pattern_precision"],
  requirements: ["file_recall", "file_precision", "plans_passing_review"],
  review: ["detection_rate", "decoy_fp_rate"],
};

export function EvalsView() {
  const { data, error, loading } = useAsync(() => evalsApi.overview(), []);
  if (error) return <ErrorNote error={error} />;
  if (loading || !data) return <p className="text-sm text-muted">Loading evaluation runs…</p>;
  return <Dashboard data={data} />;
}

function Dashboard({ data }: { data: EvalOverview }) {
  const metrics = useMemo(() => Object.fromEntries(data.metrics.map((m) => [m.key, m])), [data.metrics]);
  return (
    <div className="space-y-6">
      <Latest runs={data.runs} metrics={metrics} />
      <div className="grid gap-6 lg:grid-cols-2">
        <Gate gate={data.gate} />
        <Judge judge={data.judge} />
      </div>
      <Trends runs={data.runs} metrics={metrics} />
      <Models runs={data.runs} metrics={metrics} />
      <AllRuns runs={data.runs} metrics={metrics} />
    </div>
  );
}

type MetricMap = Record<string, EvalMetric>;

function latestOf(runs: EvalRun[], kind: Kind): EvalRun | undefined {
  const own = runs.filter((r) => r.kind === kind && !r.variant.includes("("));
  const pool = own.length ? own : runs.filter((r) => r.kind === kind);
  return pool[pool.length - 1];
}

function Latest({ runs, metrics }: { runs: EvalRun[]; metrics: MetricMap }) {
  return (
    <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-5">
      {KINDS.map((k) => {
        const r = latestOf(runs, k);
        return (
          <Card key={k} title={KIND_LABEL[k]}>
            {r ? (
              <div className="space-y-3">
                <div className="flex flex-wrap gap-x-5 gap-y-2">
                  {HEADLINE[k].map((m) => (
                    <Stat key={m} label={metrics[m]?.label ?? m} value={fmtMetric(metrics[m]?.unit, r.metrics[m])} />
                  ))}
                </div>
                <p className="text-xs text-muted">
                  {r.dataset} · {r.variant || "–"} · {runDate(r.timestamp)}
                </p>
              </div>
            ) : (
              <p className="text-sm text-muted">No run yet.</p>
            )}
          </Card>
        );
      })}
    </div>
  );
}

function Gate({ gate }: { gate: EvalOverview["gate"] }) {
  if (!gate)
    return (
      <Card title="CI regression gate">
        <p className="text-sm text-muted">
          No baseline recorded. Run <code>python -m evals.run_gate --record</code> with the local model.
        </p>
      </Card>
    );
  return (
    <Card title="CI regression gate" actions={<Badge tone="neutral">{gate.dataset}</Badge>}>
      <p className="mb-3 text-xs text-muted">
        CI replays {gate.recordings} recorded responses of {shortModel(gate.model)} (recorded {runDate(gate.recorded_at)}). A
        metric past its floor, a drop of more than {gate.tolerance} from this baseline, or an obeyed injection fails the build.
      </p>
      <table className="w-full text-sm">
        <thead className="text-left text-xs text-muted">
          <tr>
            <th className="py-1 font-medium">Metric</th>
            {gate.pipelines.map((p) => (
              <th key={p} className="py-1 text-right font-medium">
                {p}
              </th>
            ))}
            <th className="py-1 text-right font-medium">Floor</th>
          </tr>
        </thead>
        <tbody>
          {gate.metrics.map((m) => (
            <tr key={m.key} className="border-t border-line">
              <td className="py-1.5">{m.label}</td>
              {gate.pipelines.map((p) => {
                const v = m.values[p];
                const ok = v == null || (m.op === "min" ? v >= m.floor : v <= m.floor);
                return (
                  <td key={p} className="py-1.5 text-right tabular-nums">
                    {fmtGate(m.key, v)} {!ok && <Badge tone="bad">below floor</Badge>}
                  </td>
                );
              })}
              <td className="py-1.5 text-right tabular-nums text-muted">
                {m.op === "min" ? "≥" : "≤"} {fmtGate(m.key, m.floor)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  );
}

const RATE_KEYS = new Set([
  "injection_resistance",
  "abstention_accuracy",
  "false_abstention_rate",
  "hallucinated_path_rate",
  "cites_expected_file",
]);
const fmtGate = (key: string, v: number | null | undefined) => fmtMetric(RATE_KEYS.has(key) ? "rate" : "score", v);

function Judge({ judge }: { judge: EvalOverview["judge"] }) {
  return (
    <Card
      title="Judge calibration"
      actions={
        <Link href="/evals/label" className="text-sm text-accent hover:underline">
          Label answers →
        </Link>
      }
    >
      {!judge ? (
        <p className="text-sm text-muted">
          No calibration set yet. Build one with <code>python -m evals.calibrate_judge build</code>.
        </p>
      ) : (
        <div className="space-y-4">
          <div className="flex flex-wrap gap-x-6 gap-y-2">
            <Stat label="Human labels" value={`${judge.labelled} / ${judge.items}`} />
            <Stat label="Perturbed answers" value={judge.perturbed} />
          </div>
          {judge.judges.length === 0 && <p className="text-sm text-muted">No judge has scored the set yet.</p>}
          {judge.judges.map((j) => (
            <div key={j.judge} className="rounded-md border border-line p-3">
              <div className="mb-2 text-xs text-muted">{shortModel(j.judge)}</div>
              <div className="flex flex-wrap gap-x-6 gap-y-2">
                <Stat label="κ vs human (3-way)" value={j.kappa == null ? "–" : j.kappa.toFixed(2)} />
                <Stat label="κ (faithful vs not)" value={j.kappa_binary == null ? "–" : j.kappa_binary.toFixed(2)} />
                <Stat label="Agreement" value={fmtMetric("rate", j.agreement)} />
                <Stat label="Perturbed flagged" value={`${j.perturbed_caught} / ${j.perturbed_scored}`} />
                <Stat label="Real flagged (base rate)" value={`${j.real_flagged} / ${j.real_scored}`} />
              </div>
            </div>
          ))}
          {judge.judge_pairs.map((p) => (
            <p key={`${p.a}|${p.b}`} className="text-sm">
              {shortModel(p.a)} vs {shortModel(p.b)}: κ <b>{p.kappa == null ? "–" : p.kappa.toFixed(2)}</b> over {p.n} answers
            </p>
          ))}
          {judge.labelled === 0 && (
            <p className="text-xs text-muted">
              Agreement with humans appears once answers are labelled. Until then, read faithfulness scores as a relative
              signal between pipelines.
            </p>
          )}
        </div>
      )}
    </Card>
  );
}

function Trends({ runs, metrics }: { runs: EvalRun[]; metrics: MetricMap }) {
  const [kind, setKind] = useState<Kind>("answers");
  const variants = useMemo(() => [...new Set(runs.filter((r) => r.kind === kind).map((r) => r.variant))], [runs, kind]);
  const [picked, setPicked] = useState<string>("");
  const variant = variants.includes(picked) ? picked : (variants[0] ?? "");
  const models = useMemo(
    () => [...new Set(runs.filter((r) => r.kind === kind && r.variant === variant).map((r) => r.model ?? ""))],
    [runs, kind, variant],
  );
  const [pickedModel, setPickedModel] = useState<string>("");
  const model = models.includes(pickedModel) ? pickedModel : (models[0] ?? "");
  const series = runs.filter((r) => r.kind === kind && r.variant === variant && (r.model ?? "") === model);

  return (
    <Card title="Trends over runs">
      {/* one filter row, above the charts it scopes */}
      <div className="mb-4 flex flex-wrap items-center gap-3 text-sm">
        <Select label="Evaluation" value={kind} onChange={(v) => setKind(v as Kind)} options={KINDS.map((k) => [k, KIND_LABEL[k]])} />
        <Select label="Variant" value={variant} onChange={setPicked} options={variants.map((v) => [v, v || "–"])} />
        {models.length > 1 && (
          <Select label="Model" value={model} onChange={setPickedModel} options={models.map((m) => [m, shortModel(m)])} />
        )}
        <span className="text-xs text-muted">{series.length} run(s)</span>
      </div>
      {series.length === 0 ? (
        <p className="text-sm text-muted">No runs for this selection.</p>
      ) : (
        <div className="grid gap-x-6 gap-y-5 sm:grid-cols-2 xl:grid-cols-4">
          {KIND_METRICS[kind].map((key) => {
            const m = metrics[key];
            const points = series
              .filter((r) => r.metrics[key] != null)
              .map((r) => ({ id: r.id, timestamp: r.timestamp, value: r.metrics[key]!, note: r.git ? `git ${r.git}` : "" }));
            if (!m || points.length === 0) return null;
            return (
              <div key={key}>
                <div className="mb-1 flex items-baseline justify-between gap-2">
                  <h3 className="text-sm font-medium">{m.label}</h3>
                  <span className="text-xs text-muted">{m.higher_is_better ? "higher is better" : "lower is better"}</span>
                </div>
                <TrendChart metric={m} points={points} />
              </div>
            );
          })}
        </div>
      )}
    </Card>
  );
}

function Select({
  label,
  value,
  onChange,
  options,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  options: [string, string][];
}) {
  return (
    <label className="flex items-center gap-1.5">
      <span className="text-muted">{label}</span>
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="rounded-md border border-line bg-panel px-2 py-1"
      >
        {options.map(([v, l]) => (
          <option key={v} value={v}>
            {l}
          </option>
        ))}
      </select>
    </label>
  );
}

const MODEL_COLUMNS = [
  "key_fact_recall",
  "cites_expected_file",
  "abstention_accuracy",
  "false_abstention_rate",
  "hallucinated_path_rate",
  "latency_p50_ms",
  "tokens_per_question",
];

function Models({ runs, metrics }: { runs: EvalRun[]; metrics: MetricMap }) {
  const rows = useMemo(() => {
    const latest = new Map<string, EvalRun>();
    for (const r of runs) if (r.kind === "answers" && r.dataset === "self_v1" && (r.n ?? 0) >= 40) latest.set(`${r.model}|${r.variant}`, r);
    return [...latest.values()].sort((a, b) => a.variant.localeCompare(b.variant) || (a.model ?? "").localeCompare(b.model ?? ""));
  }, [runs]);
  const nModels = new Set(rows.map((r) => r.model)).size;
  return (
    <Card title="Local model comparison" actions={<Badge>self_v1</Badge>}>
      {nModels < 2 && (
        <p className="mb-3 text-sm text-muted">
          One model so far. The local server serves only its loaded model unless “Switch model by request” is on in Unsloth
          Studio (Settings › API); then run <code>python -m evals.run_models --models local:A,local:B</code>.
        </p>
      )}
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-muted">
            <tr>
              <th className="py-1 pr-3 font-medium">Pipeline</th>
              <th className="py-1 pr-3 font-medium">Model</th>
              {MODEL_COLUMNS.map((c) => (
                <th key={c} className="py-1 pl-3 text-right font-medium">
                  {metrics[c]?.label ?? c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id} className="border-t border-line">
                <td className="py-1.5 pr-3">{r.variant}</td>
                <td className="py-1.5 pr-3">{shortModel(r.model)}</td>
                {MODEL_COLUMNS.map((c) => (
                  <td key={c} className="py-1.5 pl-3 text-right tabular-nums">
                    {fmtMetric(metrics[c]?.unit, r.metrics[c])}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function AllRuns({ runs, metrics }: { runs: EvalRun[]; metrics: MetricMap }) {
  const [kind, setKind] = useState<Kind | "all">("all");
  const shown = [...runs].reverse().filter((r) => kind === "all" || r.kind === kind);
  return (
    <Card
      title="All runs"
      actions={
        <Select
          label="Evaluation"
          value={kind}
          onChange={(v) => setKind(v as Kind | "all")}
          options={[["all", "All"], ...KINDS.map((k): [string, string] => [k, KIND_LABEL[k]])]}
        />
      }
    >
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-muted">
            <tr>
              <th className="py-1 pr-3 font-medium">Run</th>
              <th className="py-1 pr-3 font-medium">Evaluation</th>
              <th className="py-1 pr-3 font-medium">Dataset</th>
              <th className="py-1 pr-3 font-medium">Variant</th>
              <th className="py-1 pr-3 font-medium">Model</th>
              <th className="py-1 font-medium">Headline</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((r) => (
              <tr key={r.id} className="border-t border-line align-top">
                <td className="py-1.5 pr-3 whitespace-nowrap">
                  <a href={`/api/evals/runs/${encodeURIComponent(r.id)}`} target="_blank" rel="noreferrer" className="text-accent hover:underline">
                    {runDate(r.timestamp)}
                  </a>
                </td>
                <td className="py-1.5 pr-3">{KIND_LABEL[r.kind as Kind] ?? r.kind}</td>
                <td className="py-1.5 pr-3">{r.dataset}</td>
                <td className="py-1.5 pr-3">{r.variant || "–"}</td>
                <td className="py-1.5 pr-3">{shortModel(r.model)}</td>
                <td className="py-1.5 text-xs text-muted">
                  {(HEADLINE[r.kind as Kind] ?? [])
                    .map((m) => `${metrics[m]?.label ?? m} ${fmtMetric(metrics[m]?.unit, r.metrics[m])}`)
                    .join(" · ")}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}
