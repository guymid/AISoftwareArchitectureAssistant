"use client";

import { graphlib, layout } from "@dagrejs/dagre";
import { Background, Controls, MarkerType, Position, ReactFlow, type Edge, type Node } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { useMemo, useState } from "react";
import type { Layer, ModuleEdge, ModuleRow } from "@/lib/api/analysis";

export const LAYER_COLOR: Record<Layer, string> = {
  presentation: "var(--layer-presentation)",
  application: "var(--layer-application)",
  infrastructure: "var(--layer-infrastructure)",
  domain: "var(--layer-domain)",
};
const NODE_W = 190;
const NODE_H = 44;

/** Module dependency graph (React Flow, dagre layout). Nodes carry their layer as a colour strip
 * plus text; cycle edges are red AND dashed, so neither layer nor cycle relies on colour alone. */
export default function DependencyGraph({
  modules,
  edges,
  onSelect,
}: {
  modules: ModuleRow[];
  edges: ModuleEdge[];
  onSelect?: (module: string) => void;
}) {
  const [cyclesOnly, setCyclesOnly] = useState(false);
  const [limit, setLimit] = useState(40);

  const { nodes, flowEdges, shown } = useMemo(() => {
    const keep = (cyclesOnly ? modules.filter((m) => m.in_cycle) : modules).slice(0, limit);
    const ids = new Set(keep.map((m) => m.module));
    const es = edges.filter((e) => ids.has(e.src) && ids.has(e.dst));
    const g = new graphlib.Graph();
    g.setGraph({ rankdir: "LR", nodesep: 18, ranksep: 70 });
    g.setDefaultEdgeLabel(() => ({}));
    keep.forEach((m) => g.setNode(m.module, { width: NODE_W, height: NODE_H }));
    es.forEach((e) => g.setEdge(e.src, e.dst));
    layout(g);
    const nodes: Node[] = keep.map((m) => {
      const p = g.node(m.module);
      return {
        id: m.module,
        position: { x: p.x - NODE_W / 2, y: p.y - NODE_H / 2 },
        sourcePosition: Position.Right,
        targetPosition: Position.Left,
        data: {
          label: (
            <div className="text-left leading-tight" title={tooltip(m)}>
              <div className="truncate font-mono text-[11px]">{m.module}</div>
              <div className="text-[10px] text-muted">
                {m.files} files · I {m.instability ?? "–"}
                {m.layer ? ` · ${m.layer}` : ""}
              </div>
            </div>
          ),
        },
        style: {
          width: NODE_W,
          padding: "4px 8px",
          background: "var(--panel)",
          color: "var(--foreground)",
          border: `1px solid ${m.in_cycle ? "var(--bad)" : "var(--line)"}`,
          borderLeft: `5px solid ${m.layer ? LAYER_COLOR[m.layer] : "var(--line)"}`,
          borderRadius: 6,
        },
      };
    });
    const flowEdges: Edge[] = es.map((e) => ({
      id: `${e.src}->${e.dst}`,
      source: e.src,
      target: e.dst,
      label: String(e.imports),
      labelStyle: { fontSize: 10, fill: "var(--muted)" },
      labelBgStyle: { fill: "var(--panel)" },
      animated: e.in_cycle,
      markerEnd: { type: MarkerType.ArrowClosed, color: e.in_cycle ? "var(--bad)" : "var(--muted)" },
      style: e.in_cycle
        ? { stroke: "var(--bad)", strokeWidth: 2, strokeDasharray: "6 3" }
        : { stroke: "var(--muted)", strokeWidth: 1, opacity: 0.6 },
    }));
    return { nodes, flowEdges, shown: keep.length };
  }, [modules, edges, cyclesOnly, limit]);

  const hasCycles = modules.some((m) => m.in_cycle);
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-4 text-xs text-muted print:hidden">
        <label className="flex items-center gap-1.5">
          <input type="checkbox" checked={cyclesOnly} onChange={(e) => setCyclesOnly(e.target.checked)} disabled={!hasCycles} />
          Only modules in cycles
        </label>
        <label className="flex items-center gap-1.5">
          Show
          <select value={limit} onChange={(e) => setLimit(Number(e.target.value))} className="rounded border border-line bg-panel px-1 py-0.5">
            {[20, 40, 80, 200].map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
          most coupled modules ({shown} of {modules.length})
        </label>
        <Legend />
      </div>
      <div className="h-[560px] rounded-md border border-line">
        <ReactFlow
          nodes={nodes}
          edges={flowEdges}
          fitView
          minZoom={0.1}
          nodesConnectable={false}
          onNodeClick={(_, n) => onSelect?.(n.id)}
          proOptions={{ hideAttribution: true }}
        >
          <Background gap={24} size={1} color="var(--line)" />
          <Controls showInteractive={false} />
        </ReactFlow>
      </div>
    </div>
  );
}

function tooltip(m: ModuleRow): string {
  return [
    m.module,
    `${m.files} files, ${m.lines} lines, ${m.types} types (${m.abstract_types} abstract)`,
    `Ca ${m.ca} · Ce ${m.ce} · I ${m.instability ?? "–"} · A ${m.abstractness} · D ${m.distance ?? "–"}`,
    m.layer ? `layer: ${m.layer}` : "layer: unassigned",
    m.in_cycle ? "in a dependency cycle" : "",
  ]
    .filter(Boolean)
    .join("\n");
}

export function Legend() {
  return (
    <span className="flex flex-wrap items-center gap-3">
      {(Object.keys(LAYER_COLOR) as Layer[]).map((l) => (
        <span key={l} className="flex items-center gap-1">
          <span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: LAYER_COLOR[l] }} />
          {l}
        </span>
      ))}
      <span className="flex items-center gap-1">
        <svg width="22" height="8" aria-hidden>
          <line x1="0" y1="4" x2="22" y2="4" stroke="var(--bad)" strokeWidth="2" strokeDasharray="6 3" />
        </svg>
        cycle
      </span>
    </span>
  );
}
