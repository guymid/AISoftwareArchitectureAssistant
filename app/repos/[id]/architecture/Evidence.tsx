"use client";

import Link from "next/link";
import { Fragment } from "react";
import type { Source } from "@/lib/api/client";

/** Text with [n] citations rendered as buttons that select an evidence item. */
export function Cited({ text, onCite, max }: { text: string; onCite: (n: number) => void; max: number }) {
  const parts = text.split(/(\[\d+(?:,\s*\d+)*\])/g);
  return (
    <>
      {parts.map((part, i) => {
        const m = /^\[(\d+(?:,\s*\d+)*)\]$/.exec(part);
        if (!m) return <Fragment key={i}>{part}</Fragment>;
        return (
          <Fragment key={i}>
            {m[1].split(/,\s*/).map((n) => (
              <Chip key={n} n={Number(n)} onCite={onCite} invalid={Number(n) > max || Number(n) < 1} />
            ))}
          </Fragment>
        );
      })}
    </>
  );
}

export function Chip({ n, onCite, invalid }: { n: number; onCite: (n: number) => void; invalid?: boolean }) {
  return (
    <button
      onClick={() => !invalid && onCite(n)}
      title={invalid ? "invalid citation (no such evidence)" : `show evidence [${n}]`}
      className={`mx-0.5 rounded px-1 font-mono text-[11px] ${invalid ? "bg-bad/15 text-bad line-through" : "bg-accent/15 text-accent hover:bg-accent/25"}`}
    >
      {n}
    </button>
  );
}

function kind(s: Source): string {
  return s.chunk_type.replace(/^tool:/, "").replace(/^fact:/, "fact · ");
}

/** The numbered evidence the model was given: computed facts, docs, configs and file outlines. */
export function EvidenceList({ repoId, items, active, onToggle }: {
  repoId: number;
  items: Source[];
  active: number | null;
  onToggle: (n: number) => void;
}) {
  return (
    <ol className="space-y-1 text-sm">
      {items.map((s) => {
        const open = active === s.chunk_id;
        const isFile = !s.path.startsWith("(");
        return (
          <li key={s.chunk_id} id={`evidence-${s.chunk_id}`} className={`rounded-md border ${open ? "border-accent" : "border-line"}`}>
            <button onClick={() => onToggle(s.chunk_id)} className="flex w-full items-baseline gap-2 px-3 py-1.5 text-left">
              <span className="font-mono text-xs text-accent">[{s.chunk_id}]</span>
              <span className="min-w-0 flex-1 truncate">{isFile ? s.path : s.header}</span>
              <span className="shrink-0 text-xs text-muted">{kind(s)}</span>
            </button>
            {open && (
              <div className="border-t border-line px-3 py-2">
                {isFile && (
                  <Link
                    href={`/repos/${repoId}?path=${encodeURIComponent(s.path)}&lines=${s.start_line}-${s.end_line}`}
                    className="text-xs text-accent hover:underline"
                  >
                    Open in repository browser
                  </Link>
                )}
                <pre className="mt-1 max-h-96 overflow-auto whitespace-pre-wrap font-mono text-xs text-muted">{s.content}</pre>
              </div>
            )}
          </li>
        );
      })}
    </ol>
  );
}
