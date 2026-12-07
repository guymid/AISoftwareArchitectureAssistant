"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState } from "react";
import { Badge, Card, ErrorNote, Stat, statusTone } from "@/app/_components/ui";
import { api, type RepoDetail } from "@/lib/api/client";
import { useAsync } from "@/lib/hooks";
import { CodeViewer } from "./CodeViewer";
import { FileTree } from "./FileTree";
import { JobProgress } from "./JobProgress";

export function RepoWorkspace({ id }: { id: number }) {
  const repo = useAsync(() => api.getRepo(id), [id], 3000);
  const r = repo.data;
  const ready = r?.current_snapshot_id != null;
  const files = useAsync(() => (ready ? api.listFiles(id) : Promise.resolve([])), [id, r?.current_snapshot_id]);
  // deep links from chat citations: ?path=src/x.py&lines=10-20
  const params = useSearchParams();
  const [selected, setSelected] = useState<string | undefined>(params.get("path") ?? undefined);
  const linked = /^(\d+)-(\d+)$/.exec(params.get("lines") ?? "");
  const initialLines: [number, number] | undefined =
    linked && selected === params.get("path") ? [Number(linked[1]), Number(linked[2])] : undefined;

  async function reindex(force: boolean) {
    await api.reindex(id, force);
    repo.reload();
  }

  if (repo.error) return <ErrorNote error={repo.error} />;
  if (!r) return <p className="text-sm text-muted">Loading…</p>;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex items-center gap-3">
            <h1 className="text-2xl font-semibold tracking-tight">{r.name}</h1>
            <Badge tone={statusTone(r.status)}>{r.status}</Badge>
          </div>
          <p className="mt-1 text-xs text-muted break-all">
            {r.source}
            {r.branch && ` · ${r.branch}`}
            {r.snapshot?.commit_sha && ` · ${r.snapshot.commit_sha.slice(0, 10)}`}
          </p>
        </div>
        <div className="flex gap-2">
          {ready && (
            <Link href={`/repos/${id}/architecture`} className="rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-white">
              Architecture
            </Link>
          )}
          {ready && (
            <Link href={`/repos/${id}/requirements`} className="rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-white">
              Requirements
            </Link>
          )}
          {ready && (
            <Link href={`/repos/${id}/reviews`} className="rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-white">
              Review
            </Link>
          )}
          <button onClick={() => reindex(false)} className="rounded-md border border-line px-3 py-1.5 text-sm hover:bg-foreground/5">
            Re-index
          </button>
          <button onClick={() => reindex(true)} className="rounded-md border border-line px-3 py-1.5 text-sm text-muted hover:bg-foreground/5" title="Rebuild even if the commit is unchanged">
            Force
          </button>
        </div>
      </div>

      {r.error && r.status === "failed" && <ErrorNote error={new Error(r.error)} />}
      {r.active_job_id != null && <JobProgress jobId={r.active_job_id} onDone={repo.reload} />}
      {r.snapshot && <SnapshotStats repo={r} />}

      {ready && (
        <div className="grid min-h-[600px] gap-4 lg:grid-cols-[300px_1fr]">
          <Card title={`Files (${files.data?.length ?? "…"})`} className="max-h-[78vh] overflow-hidden">
            <FileTree files={files.data ?? []} selected={selected} onSelect={setSelected} />
          </Card>
          {selected ? (
            <CodeViewer key={selected} repoId={id} path={selected} onNavigate={setSelected} initialLines={initialLines} />
          ) : (
            <Card>
              <p className="text-sm text-muted">Select a file to view its code, symbols and dependencies.</p>
            </Card>
          )}
        </div>
      )}
    </div>
  );
}

function SnapshotStats({ repo }: { repo: RepoDetail }) {
  const s = (repo.snapshot?.stats ?? {}) as Record<string, unknown>;
  const langs = (s.languages ?? {}) as Record<string, number>;
  return (
    <Card title="Index">
      <div className="grid grid-cols-2 gap-4 sm:grid-cols-4 lg:grid-cols-8">
        <Stat label="Files" value={String(s.files ?? "–")} />
        <Stat label="Symbols" value={String(s.symbols ?? "–")} />
        <Stat label="Chunks" value={String(s.chunks ?? "–")} />
        <Stat label="Graph edges" value={String(s.edges ?? "–")} />
        <Stat label="Packages" value={String(s.packages ?? "–")} />
        <Stat label="Embedded" value={String(s.chunks_embedded ?? "–")} />
        <Stat label="Reused vectors" value={String(s.chunks_reused ?? "–")} />
        <Stat label="Index time" value={s.total_seconds != null ? `${s.total_seconds}s` : "–"} />
      </div>
      {Object.keys(langs).length > 0 && (
        <div className="mt-4 flex flex-wrap gap-1.5">
          {Object.entries(langs).map(([l, n]) => (
            <Badge key={l}>
              {l} {n}
            </Badge>
          ))}
        </div>
      )}
    </Card>
  );
}
