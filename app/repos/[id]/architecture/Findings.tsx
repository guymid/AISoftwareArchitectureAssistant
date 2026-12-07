"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import { Badge, Card } from "@/app/_components/ui";
import type { Facts, Layer, ModuleRow } from "@/lib/api/analysis";
import { LAYER_COLOR } from "./DependencyGraph";
import { MainSequence } from "./MainSequence";

function FileLink({ repoId, path, lines }: { repoId: number; path: string; lines?: [number, number] }) {
  const q = `path=${encodeURIComponent(path)}${lines ? `&lines=${lines[0]}-${lines[1]}` : ""}`;
  return (
    <Link href={`/repos/${repoId}?${q}`} className="font-mono text-xs hover:text-accent hover:underline">
      {path}
      {lines ? `:${lines[0]}` : ""}
    </Link>
  );
}

function Table({ head, children, empty }: { head: string[]; children: ReactNode[]; empty: string }) {
  if (!children.length) return <p className="text-sm text-muted">{empty}</p>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-sm">
        <thead className="text-xs text-muted">
          <tr>
            {head.map((h) => (
              <th key={h} className="whitespace-nowrap border-b border-line px-2 py-1.5 font-medium">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="[&_td]:border-b [&_td]:border-line/60 [&_td]:px-2 [&_td]:py-1.5 tabular-nums">{children}</tbody>
      </table>
    </div>
  );
}

export function MetricsPanel({ facts }: { facts: Facts }) {
  return (
    <div className="space-y-4">
      <Card title="Main sequence (Martin)">
        <div className="grid gap-6 lg:grid-cols-[560px_1fr]">
          <MainSequence modules={facts.modules} />
          <div className="space-y-2 text-sm text-muted">
            <p>
              <b className="text-foreground">I</b> (instability) = Ce / (Ca + Ce), counting files outside the module that it
              imports (Ce) or that import it (Ca). <b className="text-foreground">A</b> (abstractness) = interfaces,
              protocols, ABCs and abstract classes ÷ types. <b className="text-foreground">D</b> = |A + I − 1|.
            </p>
            <p>
              Stable, concrete modules that many others depend on sit in the <b className="text-foreground">zone of pain</b>
              : hard to change. Utility and config modules often land there by design.
            </p>
            <p>TypeScript interfaces count as abstract only when a class implements them (most are data shapes).</p>
          </div>
        </div>
      </Card>
      <Card title={`Modules (${facts.modules.length})`}>
        <ModuleTable modules={facts.modules} />
      </Card>
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Highest fan-in files">
          <FanList items={facts.fan.fan_in} />
        </Card>
        <Card title="Highest fan-out files">
          <FanList items={facts.fan.fan_out} />
        </Card>
      </div>
    </div>
  );
}

function FanList({ items }: { items: { path: string; count: number }[] }) {
  if (!items.length) return <p className="text-sm text-muted">No resolved imports.</p>;
  return (
    <ul className="space-y-1 text-sm">
      {items.map((x) => (
        <li key={x.path} className="flex justify-between gap-2">
          <span className="truncate font-mono text-xs">{x.path}</span>
          <span className="tabular-nums text-muted">{x.count}</span>
        </li>
      ))}
    </ul>
  );
}

function LayerTag({ layer }: { layer: Layer | null }) {
  if (!layer) return <span className="text-muted">–</span>;
  return (
    <span className="flex items-center gap-1.5">
      <span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: LAYER_COLOR[layer] }} />
      {layer}
    </span>
  );
}

export function ModuleTable({ modules }: { modules: ModuleRow[] }) {
  return (
    <Table head={["Module", "Files", "Lines", "Ca", "Ce", "I", "A", "D", "Zone", "Layer"]} empty="No modules.">
      {modules.map((m) => (
        <tr key={m.module}>
          <td className="font-mono text-xs">
            {m.module}
            {m.in_cycle && (
              <span className="ml-2">
                <Badge tone="bad">cycle</Badge>
              </span>
            )}
          </td>
          <td>{m.files}</td>
          <td>{m.lines}</td>
          <td>{m.ca}</td>
          <td>{m.ce}</td>
          <td>{m.instability ?? "–"}</td>
          <td>{m.abstractness}</td>
          <td>{m.distance ?? "–"}</td>
          <td>{m.zone ? <Badge tone="warn">{m.zone}</Badge> : "–"}</td>
          <td>
            <LayerTag layer={m.layer} />
          </td>
        </tr>
      ))}
    </Table>
  );
}

export function FindingsPanel({ repoId, facts }: { repoId: number; facts: Facts }) {
  const lay = facts.layers;
  const dep = facts.dependencies;
  const hot = facts.hotspots;
  return (
    <div className="space-y-4">
      <Card title={`Dependency cycles (${facts.cycles.modules.length} module, ${facts.cycles.file_cycle_count} file)`}>
        {facts.cycles.modules.length === 0 && facts.cycles.file_cycle_count === 0 ? (
          <p className="text-sm text-muted">No cycles.</p>
        ) : (
          <ul className="space-y-1.5 text-sm">
            {facts.cycles.modules.map((c) => (
              <li key={c.members.join()}>
                <Badge tone="bad">{c.members.length} modules</Badge>{" "}
                <span className="font-mono text-xs">{c.example.join(" → ")}</span>
              </li>
            ))}
            {facts.cycles.files.map((c) => (
              <li key={c.members.join()} className="text-muted">
                <Badge>file cycle</Badge> <span className="font-mono text-xs">{c.example.join(" → ")}</span>
              </li>
            ))}
          </ul>
        )}
      </Card>

      <Card title={`Layers: ${lay.violation_count} violation(s), ${Math.round(lay.coverage * 100)}% of code files assigned`}>
        <p className="mb-3 text-xs text-muted">
          Layers come from folder and file names (api, services, repositories, domain…). Allowed direction: presentation →
          application → infrastructure → domain.
        </p>
        <LayerMatrix facts={facts} />
        {lay.violations.length > 0 && (
          <div className="mt-4">
            <Table head={["From", "Layer", "To", "Layer"]} empty="">
              {lay.violations.map((v) => (
                <tr key={`${v.src}>${v.dst}`}>
                  <td>
                    <FileLink repoId={repoId} path={v.src} />
                  </td>
                  <td>
                    <LayerTag layer={v.src_layer ?? null} />
                  </td>
                  <td>
                    <FileLink repoId={repoId} path={v.dst} />
                  </td>
                  <td>
                    <LayerTag layer={v.dst_layer ?? null} />
                  </td>
                </tr>
              ))}
            </Table>
          </div>
        )}
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title={`God classes (${facts.god_classes.length})`}>
          <p className="mb-2 text-xs text-muted">
            Two of: ≥ {facts.thresholds.god_class.methods} methods, ≥ {facts.thresholds.god_class.lines} lines, coupling ≥{" "}
            {facts.thresholds.god_class.coupling} types (or one at twice the threshold).
          </p>
          <Table head={["Class", "Methods", "Lines", "Coupling"]} empty="No god classes.">
            {facts.god_classes.map((g) => (
              <tr key={g.name + g.path}>
                <td>
                  <div className="font-mono text-xs">{g.name}</div>
                  <FileLink repoId={repoId} path={g.path} lines={[g.start_line, g.end_line]} />
                </td>
                <td>{g.methods}</td>
                <td>{g.lines}</td>
                <td>{g.coupling}</td>
              </tr>
            ))}
          </Table>
        </Card>
        <Card title={`Long functions (≥ ${facts.thresholds.long_function_lines} lines)`}>
          <Table head={["Function", "Lines"]} empty="None.">
            {facts.long_functions.map((f) => (
              <tr key={f.name + f.path + f.start_line}>
                <td>
                  <div className="font-mono text-xs">{f.name}</div>
                  <FileLink repoId={repoId} path={f.path} lines={[f.start_line, f.end_line]} />
                </td>
                <td>{f.lines}</td>
              </tr>
            ))}
          </Table>
        </Card>
      </div>

      <Card title="Hotspots (churn × complexity)">
        {hot.available ? (
          <>
            <p className="mb-2 text-xs text-muted">
              {hot.commits_scanned} commits scanned. Complexity is a decision-point count (approximate, for ranking only).
            </p>
            <Table head={["File", "Commits", "Lines changed", "Complexity", "Score"]} empty="No hotspots.">
              {hot.items.map((h) => (
                <tr key={h.path}>
                  <td>
                    <FileLink repoId={repoId} path={h.path} />
                  </td>
                  <td>{h.commits}</td>
                  <td>{h.lines_changed}</td>
                  <td>{h.complexity}</td>
                  <td>{h.score}</td>
                </tr>
              ))}
            </Table>
          </>
        ) : (
          <p className="text-sm text-muted">Not available: {hot.reason}</p>
        )}
      </Card>

      <Card title={`Dependencies (${dep.total} declared)`}>
        <div className="space-y-3 text-sm">
          <DepList title="Version conflicts" items={dep.conflicts.map((c) => `${c.name}: ${c.versions.map((v) => `${v.version} (${v.manifest})`).join(" vs ")}`)} />
          <DepList title="Declared in several scopes" items={dep.duplicates.map((d) => `${d.name} (${d.scopes.join(", ")}) in ${d.manifest}`)} />
          <DepList title="Unpinned (prod)" items={dep.unpinned.map((u) => `${u.name} in ${u.manifest}`)} />
          <DepList title="Possibly unused" note={dep.possibly_unused_note} items={dep.possibly_unused.map((u) => `${u.name} (${u.manifest})`)} />
          {dep.outdated === null ? (
            <p className="text-xs text-muted">
              Outdated check not run: set <code>ANALYSIS_CHECK_REGISTRY=true</code> to look up latest versions on PyPI/npm
              (sends package names to the registries).
            </p>
          ) : (
            <DepList title="Outdated majors" items={dep.outdated.map((o) => `${o.name} ${o.declared} → ${o.latest}`)} />
          )}
        </div>
      </Card>

      {facts.drift && (
        <Card title={`Drift since ${facts.drift.previous_commit?.slice(0, 10) ?? "the previous snapshot"}`}>
          <ul className="space-y-1 text-sm">
            <li>New module cycles: {facts.drift.new_module_cycles.length ? facts.drift.new_module_cycles.join("; ") : "none"}</li>
            <li>Resolved module cycles: {facts.drift.resolved_module_cycles.length || "none"}</li>
            <li>
              Layer violations: {facts.drift.layer_violations_delta >= 0 ? "+" : ""}
              {facts.drift.layer_violations_delta}
            </li>
            {facts.drift.rules.map((r) => (
              <li key={r.rule}>
                <code>{r.rule}</code>: {r.before} → {r.after} violation(s)
              </li>
            ))}
          </ul>
        </Card>
      )}
    </div>
  );
}

function DepList({ title, items, note }: { title: string; items: string[]; note?: string }) {
  return (
    <div>
      <div className="text-xs font-medium text-muted">
        {title} ({items.length})
      </div>
      {items.length ? (
        <ul className="mt-1 list-disc pl-5 font-mono text-xs">
          {items.slice(0, 30).map((t) => (
            <li key={t}>{t}</li>
          ))}
        </ul>
      ) : (
        <p className="text-xs text-muted">None.</p>
      )}
      {note && items.length > 0 && <p className="mt-1 text-xs text-muted">{note}</p>}
    </div>
  );
}

function LayerMatrix({ facts }: { facts: Facts }) {
  const order = facts.layers.order;
  const cell = (a: Layer, b: Layer) => facts.layers.matrix.find((m) => m.src === a && m.dst === b)?.imports ?? 0;
  const bad = (a: Layer, b: Layer) => order.indexOf(a) > order.indexOf(b);
  return (
    <table className="text-xs tabular-nums">
      <thead>
        <tr>
          <th className="px-2 py-1 text-left font-normal text-muted">from ↓ / to →</th>
          {order.map((l) => (
            <th key={l} className="px-2 py-1 font-medium">
              <LayerTag layer={l} />
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {order.map((a) => (
          <tr key={a}>
            <td className="px-2 py-1">
              <LayerTag layer={a} /> <span className="text-muted">({facts.layers.files[a] ?? 0} files)</span>
            </td>
            {order.map((b) => {
              const n = cell(a, b);
              return (
                <td key={b} className={`px-2 py-1 text-center ${n && bad(a, b) ? "font-semibold text-bad" : n ? "" : "text-muted"}`}>
                  {n || "·"}
                  {n > 0 && bad(a, b) ? " ✗" : ""}
                </td>
              );
            })}
          </tr>
        ))}
      </tbody>
    </table>
  );
}
