import Link from "next/link";
import { HealthPanel } from "./_components/HealthPanel";
import { Card } from "./_components/ui";

const STAGES = [
  ["1", "Repository ingestion", "Tree-sitter symbols, chunks, import/call graph, dependency manifests", "done"],
  ["2", "RAG with citations", "Vector, FTS5 keyword and hybrid search, citation validation, abstention", "done"],
  ["3", "Agentic RAG", "Planner, ReAct agent with 10 code tools, evidence reviewer", "done"],
  ["4", "Architecture analysis", "Patterns, cycles, coupling metrics, diagrams", "done"],
  ["5", "Requirements analysis", "Business requirement → implementation plan", "done"],
  ["6", "Multi-agent review", "Architecture, security and feasibility reviewers", "done"],
  ["7", "Evaluation", "Retrieval P/R, faithfulness, latency, model comparison", "next"],
] as const;

export default function Home() {
  return (
    <div className="grid gap-6 lg:grid-cols-[1fr_380px]">
      <div className="space-y-6">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">AI Software Architecture Assistant</h1>
          <p className="mt-1 text-muted">
            Local-first: every model call goes to the local LLM unless a run explicitly enables OpenRouter.
          </p>
        </div>
        <Card title="Build stages">
          <ol className="divide-y divide-line">
            {STAGES.map(([n, name, desc, state]) => (
              <li key={n} className="flex items-center gap-4 py-2.5">
                <span className="w-5 text-sm text-muted tabular-nums">{n}</span>
                <div className="flex-1">
                  <div className="text-sm font-medium">{name}</div>
                  <div className="text-xs text-muted">{desc}</div>
                </div>
                {state && <span className={`text-xs ${state === "done" ? "text-ok" : "text-warn"}`}>{state}</span>}
              </li>
            ))}
          </ol>
        </Card>
        <Link href="/repos" className="inline-block rounded-md bg-accent px-4 py-2 text-sm font-medium text-white">
          Import a repository →
        </Link>
      </div>
      <HealthPanel />
    </div>
  );
}
