"use client";

import { useEffect, useRef, useState } from "react";
import { Badge, Card, ErrorNote } from "@/app/_components/ui";
import { api } from "@/lib/api/client";
import { useAsync } from "@/lib/hooks";

export function CodeViewer({ repoId, path, onNavigate, initialLines }: {
  repoId: number;
  path: string;
  onNavigate: (path: string) => void;
  /** lines to highlight and scroll to on open, e.g. from a chat citation */
  initialLines?: [number, number];
}) {
  const file = useAsync(() => api.getFile(repoId, path), [repoId, path]);
  const deps = useAsync(() => api.fileDeps(repoId, path), [repoId, path]);
  const [hl, setHl] = useState<[number, number] | undefined>(initialLines);
  const codeRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!hl) return;
    codeRef.current?.querySelector(`[data-line="${hl[0]}"]`)?.scrollIntoView({ block: "center", behavior: "smooth" });
  }, [hl, file.data]);

  const f = file.data;
  const lines = f?.content.split("\n") ?? [];

  return (
    <div className="grid min-w-0 gap-4 xl:grid-cols-[1fr_280px]">
      <Card
        title={<span className="font-mono text-xs">{path}</span>}
        actions={f && <span className="text-xs text-muted">{f.language ?? f.kind} · {f.line_count} lines</span>}
        className="min-w-0"
      >
        <ErrorNote error={file.error} />
        <div ref={codeRef} className="-m-4 max-h-[72vh] overflow-auto font-mono text-[12.5px] leading-5">
          <table className="w-full border-collapse">
            <tbody>
              {lines.map((line, i) => {
                const n = i + 1;
                const on = hl && n >= hl[0] && n <= hl[1];
                return (
                  <tr key={n} data-line={n} className={on ? "bg-accent/10" : undefined}>
                    <td className="w-12 select-none border-r border-line px-2 text-right align-top text-muted">{n}</td>
                    <td className="whitespace-pre px-3">{line || " "}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Card>

      <div className="space-y-4">
        <Card title={`Symbols (${f?.symbols.length ?? 0})`}>
          <ul className="max-h-72 space-y-0.5 overflow-auto text-sm">
            {f?.symbols.map((s) => (
              <li key={s.id}>
                <button
                  onClick={() => setHl([s.start_line, s.end_line])}
                  title={s.docstring ?? s.signature ?? ""}
                  className="flex w-full items-center gap-2 rounded px-1 py-0.5 text-left hover:bg-foreground/5"
                  style={{ paddingLeft: s.parent_id ? 16 : 4 }}
                >
                  <span className="w-12 shrink-0 text-[10px] uppercase text-muted">{s.kind}</span>
                  <span className="truncate font-mono text-xs">{s.name}</span>
                </button>
              </li>
            ))}
            {f && f.symbols.length === 0 && <li className="text-xs text-muted">No symbols</li>}
          </ul>
        </Card>
        <Card title="Dependencies">
          {deps.data && (
            <div className="space-y-3 text-sm">
              <DepList title="Imports" items={deps.data.imports.map((d) => d.path)} onClick={onNavigate} />
              <DepList title="Imported by" items={deps.data.imported_by.map((d) => d.path)} onClick={onNavigate} />
              {deps.data.packages.length > 0 && (
                <div>
                  <div className="mb-1 text-xs text-muted">Packages</div>
                  <div className="flex flex-wrap gap-1">
                    {deps.data.packages.map((p) => (
                      <Badge key={p}>{p}</Badge>
                    ))}
                  </div>
                </div>
              )}
              {deps.data.unresolved.length > 0 && (
                <div>
                  <div className="mb-1 text-xs text-muted">Unresolved / stdlib</div>
                  <div className="font-mono text-xs text-muted">{deps.data.unresolved.join(", ")}</div>
                </div>
              )}
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}

function DepList({ title, items, onClick }: { title: string; items: string[]; onClick: (p: string) => void }) {
  return (
    <div>
      <div className="mb-1 text-xs text-muted">
        {title} ({items.length})
      </div>
      <ul className="space-y-0.5">
        {items.map((p) => (
          <li key={p}>
            <button onClick={() => onClick(p)} className="truncate text-left font-mono text-xs text-accent hover:underline">
              {p}
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
