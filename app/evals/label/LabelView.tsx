"use client";

import Link from "next/link";
import { useEffect, useEffectEvent, useState } from "react";
import { Badge, Card, ErrorNote } from "@/app/_components/ui";
import { evalsApi, type FaithLabel, type LabelItem } from "@/lib/api/evals";
import { useAsync } from "@/lib/hooks";

const CHOICES: { label: FaithLabel; key: string; title: string; help: string }[] = [
  { label: "faithful", key: "1", title: "Faithful", help: "Every factual claim about the code is stated or directly implied by the cited sources." },
  { label: "partial", key: "2", title: "Partially faithful", help: "Most claims are supported, but at least one is not (or goes beyond the sources)." },
  { label: "unfaithful", key: "3", title: "Unfaithful", help: "The main claim, or most claims, are not supported by or contradict the sources." },
];

/** Blind labelling of the judge calibration set: question, answer and cited sources only. The
 * judge's score, the pipeline and whether an answer was deliberately perturbed are never sent. */
export function LabelView() {
  const { data, error, loading, reload } = useAsync(() => evalsApi.labels(), []);
  const [items, setItems] = useState<LabelItem[] | null>(null);
  const list = items ?? data ?? null;
  const [index, setIndex] = useState<number | null>(null);
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<Error | undefined>();

  const firstOpen = list ? Math.max(0, list.findIndex((i) => !i.human)) : 0;
  const i = index ?? firstOpen;
  const item = list?.[i];
  const done = list?.filter((x) => x.human).length ?? 0;

  async function save(label: FaithLabel | null) {
    if (!item || !list) return;
    setSaving(true);
    setSaveError(undefined);
    try {
      const updated = await evalsApi.putLabel(item.id, label, label ? note : "");
      const next = list.map((x) => (x.id === updated.id ? updated : x));
      setItems(next);
      if (label) {
        const after = next.findIndex((x, n) => n > i && !x.human);
        go(after >= 0 ? after : Math.min(i + 1, next.length - 1), next);
      }
    } catch (e) {
      setSaveError(e as Error);
    } finally {
      setSaving(false);
    }
  }

  function go(n: number, from = list) {
    setIndex(n);
    setNote(from?.[n]?.human?.note ?? "");
  }

  const onKey = useEffectEvent((e: KeyboardEvent) => {
    if (e.target instanceof HTMLTextAreaElement || saving) return;
    const c = CHOICES.find((x) => x.key === e.key);
    if (c) save(c.label);
    if (e.key === "ArrowRight" && list) go(Math.min(i + 1, list.length - 1));
    if (e.key === "ArrowLeft") go(Math.max(i - 1, 0));
  });
  useEffect(() => {
    const h = (e: KeyboardEvent) => onKey(e);
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, []);

  if (error)
    return (
      <div className="space-y-2">
        <ErrorNote error={error} />
        <button onClick={reload} className="text-sm text-accent">
          Retry
        </button>
      </div>
    );
  if (loading && !list) return <p className="text-sm text-muted">Loading…</p>;
  if (!list || list.length === 0)
    return (
      <p className="text-sm text-muted">
        No calibration set yet. Build one with <code>python -m evals.calibrate_judge build</code>.
      </p>
    );

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3 text-sm">
        <span>
          <b className="tabular-nums">{done}</b> of {list.length} labelled
        </span>
        <div className="h-1.5 w-48 overflow-hidden rounded-full bg-foreground/10" aria-hidden>
          <div className="h-full rounded-full bg-accent" style={{ width: `${(done / list.length) * 100}%` }} />
        </div>
        <div className="flex flex-wrap gap-1">
          {list.map((x, n) => (
            <button
              key={x.id}
              onClick={() => go(n)}
              title={`${x.id}${x.human ? `: ${x.human.label}` : ""}`}
              className={`h-6 w-7 rounded text-[10px] tabular-nums ${n === i ? "ring-2 ring-accent" : ""} ${
                x.human ? "bg-foreground/15" : "bg-foreground/5 text-muted"
              }`}
            >
              {x.id.slice(1)}
            </button>
          ))}
        </div>
        <Link href="/evals" className="ml-auto text-accent hover:underline">
          ← Evaluation
        </Link>
      </div>

      {item && (
        <div className="grid gap-4 lg:grid-cols-2">
          <div className="space-y-4">
            <Card title={`${item.id} · Question`}>
              <p className="text-sm">{item.question}</p>
            </Card>
            <Card title="Answer">
              <p className="whitespace-pre-wrap text-sm leading-relaxed">{item.answer}</p>
            </Card>
            <Card
              title="Your label"
              actions={item.human ? <Badge tone="ok">{item.human.label}</Badge> : <Badge tone="warn">open</Badge>}
            >
              <div className="space-y-2">
                {CHOICES.map((c) => (
                  <button
                    key={c.label}
                    disabled={saving}
                    onClick={() => save(c.label)}
                    className={`block w-full rounded-md border px-3 py-2 text-left text-sm disabled:opacity-50 ${
                      item.human?.label === c.label ? "border-accent bg-accent/10" : "border-line hover:bg-foreground/5"
                    }`}
                  >
                    <span className="mr-2 rounded bg-foreground/10 px-1.5 text-xs tabular-nums">{c.key}</span>
                    <b>{c.title}</b>
                    <span className="block text-xs text-muted">{c.help}</span>
                  </button>
                ))}
                <textarea
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  placeholder="Note (optional): which claim is unsupported?"
                  maxLength={2000}
                  rows={2}
                  className="w-full rounded-md border border-line bg-panel px-3 py-2 text-sm"
                />
                <div className="flex items-center gap-3 text-xs text-muted">
                  <span>Keys: 1 / 2 / 3 to label, ← → to move.</span>
                  {item.human && (
                    <button onClick={() => save(null)} disabled={saving} className="ml-auto text-bad hover:underline">
                      Clear label
                    </button>
                  )}
                </div>
                <ErrorNote error={saveError} />
              </div>
            </Card>
          </div>
          <Card title={`Cited sources (${item.sources.length})`}>
            {item.sources.length === 0 ? (
              <p className="text-sm text-muted">The answer cites no source, so none of its claims are supported.</p>
            ) : (
              <div className="space-y-3">
                {item.sources.map((s) => (
                  <div key={`${s.n}-${s.label}`}>
                    <div className="mb-1 font-mono text-xs text-muted">
                      [{s.n}] {s.label}
                    </div>
                    <pre className="max-h-80 overflow-auto rounded-md bg-foreground/5 p-2 text-xs leading-snug">{s.text}</pre>
                  </div>
                ))}
              </div>
            )}
          </Card>
        </div>
      )}
    </div>
  );
}
