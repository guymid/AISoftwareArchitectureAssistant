"use client";

import { useState } from "react";
import { fmtMetric, runDate, type EvalMetric } from "@/lib/api/evals";

export interface TrendPoint {
  id: string;
  timestamp: string;
  value: number;
  note: string;
}

const W = 320;
const H = 150;
const PAD = { l: 40, r: 44, t: 12, b: 22 };
const PW = W - PAD.l - PAD.r;
const PH = H - PAD.t - PAD.b;

/** One metric over successive runs (a small multiple: single series, so no legend; the card title
 * names it). Runs are evenly spaced in time order: they are irregular events, not a time series.
 * Scores and rates use a fixed 0–1 axis so a small wobble near 1.0 does not look like a collapse. */
export function TrendChart({ metric, points }: { metric: EvalMetric; points: TrendPoint[] }) {
  const [hover, setHover] = useState<number | null>(null);
  const bounded = metric.unit === "score" || metric.unit === "rate";
  const max = bounded ? 1 : Math.max(...points.map((p) => p.value), 1) * 1.15;
  const x = (i: number) => PAD.l + (points.length === 1 ? PW / 2 : (i * PW) / (points.length - 1));
  const y = (v: number) => PAD.t + (1 - v / max) * PH;
  const ticks = bounded ? [0, 0.5, 1] : [0, max / 2, max];
  const last = points[points.length - 1];
  const step = points.length > 1 ? PW / (points.length - 1) : PW;

  return (
    <div className="relative">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="w-full"
        role="img"
        aria-label={`${metric.label} over ${points.length} runs, latest ${fmtMetric(metric.unit, last?.value)}`}
        onMouseLeave={() => setHover(null)}
      >
        {ticks.map((t) => (
          <g key={t}>
            <line x1={PAD.l} x2={W - PAD.r} y1={y(t)} y2={y(t)} stroke="var(--line)" strokeWidth={1} />
            <text x={PAD.l - 6} y={y(t) + 3} textAnchor="end" fontSize={9} fill="var(--muted)">
              {fmtMetric(metric.unit, t)}
            </text>
          </g>
        ))}
        {points.length > 0 && (
          <>
            <text x={PAD.l} y={H - 6} fontSize={9} fill="var(--muted)">
              {points[0].timestamp.slice(0, 10)}
            </text>
            {points.length > 1 && (
              <text x={W - PAD.r} y={H - 6} fontSize={9} fill="var(--muted)" textAnchor="end">
                {last.timestamp.slice(0, 10)}
              </text>
            )}
          </>
        )}
        {hover != null && (
          <line x1={x(hover)} x2={x(hover)} y1={PAD.t} y2={PAD.t + PH} stroke="var(--muted)" strokeWidth={1} strokeDasharray="3 3" />
        )}
        {points.length > 1 && (
          <polyline
            points={points.map((p, i) => `${x(i)},${y(p.value)}`).join(" ")}
            fill="none"
            stroke="var(--accent)"
            strokeWidth={2}
            strokeLinejoin="round"
            strokeLinecap="round"
          />
        )}
        {points.map((p, i) => (
          <circle
            key={p.id}
            cx={x(i)}
            cy={y(p.value)}
            r={hover === i ? 5 : 4}
            fill="var(--accent)"
            stroke="var(--panel)"
            strokeWidth={2}
          />
        ))}
        {last && (
          <text x={x(points.length - 1) + 8} y={y(last.value) + 3} fontSize={10} fontWeight={600} fill="var(--foreground)">
            {fmtMetric(metric.unit, last.value)}
          </text>
        )}
        {/* hit columns: the pointer finds the nearest run, it never has to land on a 4px dot */}
        {points.map((p, i) => (
          <rect
            key={`hit-${p.id}`}
            x={x(i) - step / 2}
            y={PAD.t}
            width={Math.max(step, 24)}
            height={PH}
            fill="transparent"
            tabIndex={0}
            aria-label={`${runDate(p.timestamp)}: ${fmtMetric(metric.unit, p.value)}`}
            onMouseEnter={() => setHover(i)}
            onFocus={() => setHover(i)}
            onBlur={() => setHover(null)}
          />
        ))}
      </svg>
      {hover != null && points[hover] && (
        <div
          className="pointer-events-none absolute top-0 z-10 rounded-md border border-line bg-panel px-2 py-1 text-xs shadow-sm"
          style={{
            left: `${(x(hover) / W) * 100}%`,
            transform: x(hover) > W / 2 ? "translateX(calc(-100% - 8px))" : "translateX(8px)",
          }}
        >
          <div className="font-semibold tabular-nums">{fmtMetric(metric.unit, points[hover].value)}</div>
          <div className="text-muted">{runDate(points[hover].timestamp)}</div>
          {points[hover].note && <div className="text-muted">{points[hover].note}</div>}
        </div>
      )}
    </div>
  );
}
