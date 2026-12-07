"use client";

import { useMemo, useState } from "react";
import type { FileEntry } from "@/lib/api/client";

interface Node {
  name: string;
  path: string;
  children: Map<string, Node>;
  file?: FileEntry;
}

function build(files: FileEntry[]): Node {
  const root: Node = { name: "", path: "", children: new Map() };
  for (const f of files) {
    let cur = root;
    const parts = f.path.split("/");
    parts.forEach((part, i) => {
      const path = parts.slice(0, i + 1).join("/");
      if (!cur.children.has(part)) cur.children.set(part, { name: part, path, children: new Map() });
      cur = cur.children.get(part)!;
      if (i === parts.length - 1) cur.file = f;
    });
  }
  return root;
}

const KIND_DOT: Record<string, string> = { code: "bg-accent", doc: "bg-ok", config: "bg-warn", other: "bg-muted" };

export function FileTree({ files, selected, onSelect }: {
  files: FileEntry[];
  selected?: string;
  onSelect: (path: string) => void;
}) {
  const [filter, setFilter] = useState("");
  const [open, setOpen] = useState<Set<string>>(new Set());
  const shown = useMemo(
    () => (filter ? files.filter((f) => f.path.toLowerCase().includes(filter.toLowerCase())) : files),
    [files, filter],
  );
  const tree = useMemo(() => build(shown), [shown]);

  const toggle = (p: string) =>
    setOpen((s) => {
      const n = new Set(s);
      if (n.has(p)) n.delete(p);
      else n.add(p);
      return n;
    });

  function render(node: Node, depth: number) {
    const entries = [...node.children.values()].sort((a, b) =>
      !!a.file === !!b.file ? a.name.localeCompare(b.name) : a.file ? 1 : -1,
    );
    return entries.map((n) => {
      const isOpen = filter !== "" || open.has(n.path);
      if (n.file) {
        return (
          <button
            key={n.path}
            onClick={() => onSelect(n.path)}
            style={{ paddingLeft: depth * 12 + 8 }}
            className={`flex w-full items-center gap-2 rounded py-0.5 pr-2 text-left text-sm ${selected === n.path ? "bg-accent/15 text-accent" : "hover:bg-foreground/5"}`}
          >
            <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${KIND_DOT[n.file.kind] ?? "bg-muted"}`} />
            <span className="truncate">{n.name}</span>
            {n.file.is_test && <span className="text-[10px] text-muted">test</span>}
          </button>
        );
      }
      return (
        <div key={n.path}>
          <button
            onClick={() => toggle(n.path)}
            style={{ paddingLeft: depth * 12 + 4 }}
            className="flex w-full items-center gap-1 rounded py-0.5 text-left text-sm text-muted hover:bg-foreground/5"
          >
            <span className="w-3 text-xs">{isOpen ? "▾" : "▸"}</span>
            {n.name}
          </button>
          {isOpen && render(n, depth + 1)}
        </div>
      );
    });
  }

  return (
    <div className="flex h-full flex-col gap-2">
      <input
        value={filter}
        onChange={(e) => setFilter(e.target.value)}
        placeholder="Filter files…"
        className="rounded-md border border-line bg-background px-2 py-1.5 text-sm"
      />
      <div className="-mx-2 max-h-[68vh] overflow-auto">{render(tree, 0)}</div>
    </div>
  );
}
