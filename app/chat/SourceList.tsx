"use client";

import Link from "next/link";
import { useEffect, useRef } from "react";
import type { Source } from "@/lib/api/client";

const SIGNAL_LABELS: [string, string][] = [
  ["vector_rank", "vec #"],
  ["keyword_rank", "kw #"],
  ["rrf", "rrf"],
  ["rerank", "rerank"],
];

/** Location of a source; agent evidence may have no line range (directory tree, SQL result). */
function location(s: Source): string {
  return s.start_line > 0 ? `${s.path}:${s.start_line}-${s.end_line}` : s.path;
}

/** A file that can be opened in the repository browser (not "(sql_query)" or a directory). */
function openable(s: Source): boolean {
  return !s.path.startsWith("(") && s.start_line > 0;
}

/** Retrieved sources (or agent evidence) with what produced them; the active one is expanded. */
export function SourceList({ repoId, sources, cited, active, onToggle }: {
  repoId: number;
  sources: Source[];
  cited: number[];
  active: number | undefined;
  onToggle: (n: number) => void;
}) {
  const refs = useRef<Record<number, HTMLLIElement | null>>({});
  useEffect(() => {
    if (active) refs.current[active]?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [active]);

  return (
    <ol className="space-y-1.5">
      {sources.map((s, i) => {
        const n = i + 1;
        const open = active === n;
        const isCited = cited.includes(n);
        return (
          <li
            key={s.chunk_id}
            ref={(el) => {
              refs.current[n] = el;
            }}
            className={`rounded-md border ${open ? "border-accent/60" : "border-line"} bg-panel`}
          >
            <button onClick={() => onToggle(n)} className="flex w-full items-start gap-2 px-2.5 py-1.5 text-left">
              <span
                className={`mt-0.5 inline-flex h-[18px] min-w-[18px] items-center justify-center rounded px-1 text-[11px] font-semibold ${
                  isCited ? "bg-accent/15 text-accent" : "bg-foreground/10 text-muted"
                }`}
              >
                {n}
              </span>
              <span className="min-w-0 flex-1">
                <span className="block truncate font-mono text-xs">{location(s)}</span>
                {s.symbol && <span className="block truncate text-xs text-muted">{s.symbol}</span>}
              </span>
              {s.chunk_type.startsWith("tool:") ? (
                <span className="shrink-0 font-mono text-[11px] text-muted">{s.chunk_type.slice(5)}</span>
              ) : (
                <span className="shrink-0 text-[11px] tabular-nums text-muted">{s.score.toFixed(3)}</span>
              )}
            </button>
            {open && (
              <div className="border-t border-line">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-2.5 py-1.5 text-[11px] text-muted">
                  {SIGNAL_LABELS.filter(([k]) => s.signals[k] != null).map(([k, label]) => (
                    <span key={k} className="tabular-nums">
                      {label} {k.endsWith("_rank") ? s.signals[k] : Number(s.signals[k]).toFixed(k === "rrf" ? 4 : 2)}
                    </span>
                  ))}
                  {openable(s) && (
                    <Link
                      href={`/repos/${repoId}?path=${encodeURIComponent(s.path)}&lines=${s.start_line}-${s.end_line}`}
                      target="_blank"
                      className="ml-auto text-accent hover:underline"
                    >
                      open in browser ↗
                    </Link>
                  )}
                </div>
                <pre className="max-h-72 overflow-auto border-t border-line px-2.5 py-2 font-mono text-[11.5px] leading-[1.15rem]">
                  {s.content}
                </pre>
              </div>
            )}
          </li>
        );
      })}
    </ol>
  );
}
