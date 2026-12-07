"use client";

import { useState } from "react";
import type { ModuleRow } from "@/lib/api/analysis";

const W = 520;
const H = 340;
const PAD = { l: 44, r: 16, t: 14, b: 38 };
const PW = W - PAD.l - PAD.r;
const PH = H - PAD.t - PAD.b;
const x = (i: number) => PAD.l + i * PW;
const y = (a: number) => PAD.t + (1 - a) * PH;

/** Martin's main sequence: abstractness (A) against instability (I), one dot per module. Modules
 * near the dashed line A + I = 1 are balanced; bottom-left is the zone of pain (stable and
 * concrete), top-right the zone of uselessness (abstract and unused). Single series: no legend;
 * the module table on this page is the table view. */
export function MainSequence({ modules }: { modules: ModuleRow[] }) {
  const pts = modules.filter((m) => m.instability != null);
  const [hover, setHover] = useState<ModuleRow | null>(null);
  // direct labels only for the modules in a zone (at most 6), never on every point
  const labelled = new Set(
    pts
      .filter((m) => m.zone)
      .sort((a, b) => (b.distance ?? 0) - (a.distance ?? 0))
      .slice(0, 6)
      .map((m) => m.module),
  );
  if (!pts.length) return <p className="text-sm text-muted">No module has dependencies, so instability is undefined.</p>;

  return (
    <div className="relative">
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full max-w-[560px]" role="img" aria-label="Abstractness versus instability per module">
        {[0, 0.25, 0.5, 0.75, 1].map((t) => (
          <g key={t}>
            <line x1={x(0)} x2={x(1)} y1={y(t)} y2={y(t)} stroke="var(--line)" strokeWidth={1} />
            <text x={PAD.l - 8} y={y(t) + 3} textAnchor="end" fontSize={10} fill="var(--muted)">
              {t}
            </text>
            <text x={x(t)} y={H - PAD.b + 14} textAnchor="middle" fontSize={10} fill="var(--muted)">
              {t}
            </text>
          </g>
        ))}
        <line x1={x(0)} y1={y(1)} x2={x(1)} y2={y(0)} stroke="var(--muted)" strokeWidth={1.5} strokeDasharray="5 4" />
        <text x={x(0.02)} y={y(0.04)} fontSize={10} fill="var(--muted)">
          zone of pain
        </text>
        <text x={x(0.98)} y={y(0.94)} fontSize={10} fill="var(--muted)" textAnchor="end">
          zone of uselessness
        </text>
        <text x={x(0.5)} y={H - 6} textAnchor="middle" fontSize={11} fill="var(--muted)">
          Instability I = Ce / (Ca + Ce)
        </text>
        <text transform={`translate(12 ${y(0.5)}) rotate(-90)`} textAnchor="middle" fontSize={11} fill="var(--muted)">
          Abstractness A
        </text>
        {pts.map((m) => (
          <g key={m.module} onMouseEnter={() => setHover(m)} onMouseLeave={() => setHover(null)}>
            <circle cx={x(m.instability!)} cy={y(m.abstractness)} r={11} fill="transparent" />
            <circle
              cx={x(m.instability!)}
              cy={y(m.abstractness)}
              r={hover?.module === m.module ? 6 : 4.5}
              fill="var(--accent)"
              fillOpacity={0.85}
              stroke="var(--panel)"
              strokeWidth={2}
            />
            {labelled.has(m.module) && (
              <text
                x={x(m.instability!) + (m.instability! > 0.7 ? -8 : 8)}
                y={y(m.abstractness) - 8}
                textAnchor={m.instability! > 0.7 ? "end" : "start"}
                fontSize={10}
                fill="var(--foreground)"
              >
                {m.module.split("/").slice(-2).join("/")}
              </text>
            )}
          </g>
        ))}
      </svg>
      {hover && (
        <div
          className="pointer-events-none absolute z-10 rounded-md border border-line bg-panel px-2.5 py-1.5 text-xs shadow"
          style={{
            left: `${(x(hover.instability!) / W) * 100}%`,
            top: `${(y(hover.abstractness) / H) * 100}%`,
            transform: "translate(12px, -110%)",
          }}
        >
          <div className="font-mono">{hover.module}</div>
          <div className="text-muted tabular-nums">
            I {hover.instability} · A {hover.abstractness} · D {hover.distance} · Ca {hover.ca} · Ce {hover.ce}
          </div>
          {hover.zone && <div className="text-muted">zone of {hover.zone}</div>}
        </div>
      )}
    </div>
  );
}
