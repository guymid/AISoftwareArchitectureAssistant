"use client";

import { useEffect } from "react";
import { Card } from "@/app/_components/ui";
import { api } from "@/lib/api/client";
import { useAsync } from "@/lib/hooks";

const INGEST_STAGES = ["checkout", "discover", "parse", "graph", "embedding", "analysis", "done"];

export function JobProgress({
  jobId,
  onDone,
  stages = INGEST_STAGES,
  title = `Indexing job #${jobId}`,
}: {
  jobId: number;
  onDone: () => void;
  stages?: string[];
  title?: string;
}) {
  const job = useAsync(() => api.getJob(jobId), [jobId], 1000);
  const j = job.data;
  const p = (j?.progress ?? {}) as { stage?: string; done?: number; total?: number };
  const finished = j?.status === "done" || j?.status === "failed";

  useEffect(() => {
    if (finished) onDone();
  }, [finished, onDone]);

  const pct = p.total ? Math.round(((p.done ?? 0) / p.total) * 100) : undefined;
  return (
    <Card title={title}>
      <div className="flex gap-2 text-xs">
        {stages.map((s) => (
          <span key={s} className={s === p.stage ? "font-semibold text-accent" : "text-muted"}>
            {s}
          </span>
        ))}
      </div>
      <div className="mt-3 h-2 overflow-hidden rounded bg-foreground/10">
        <div className="h-full bg-accent transition-all" style={{ width: `${pct ?? stagePct(stages, p.stage, j?.status)}%` }} />
      </div>
      <p className="mt-2 text-xs text-muted">
        {j?.status ?? "…"}
        {p.total ? ` · ${p.done}/${p.total}` : ""}
        {j?.error ? ` · ${j.error}` : ""}
      </p>
    </Card>
  );
}

/** Without a done/total count, show progress by stage position. */
function stagePct(stages: string[], stage: string | undefined, status: string | undefined): number {
  if (status === "done") return 100;
  const i = stage ? stages.indexOf(stage) : -1;
  return i >= 0 ? Math.max(5, Math.round((i / (stages.length - 1)) * 100)) : status === "running" ? 5 : 0;
}
