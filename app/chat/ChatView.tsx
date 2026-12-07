"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useRef, useState } from "react";
import { Badge, Card, ErrorNote } from "@/app/_components/ui";
import {
  api,
  streamAsk,
  type AgentStep,
  type AskResponse,
  type Pipeline,
  type RetrievalInfo,
  type RetrievalMode,
  type Source,
} from "@/lib/api/client";
import { useAsync } from "@/lib/hooks";
import { AgentTrace } from "./AgentTrace";
import { Answer } from "./Answer";
import { SourceList } from "./SourceList";

interface Turn {
  id: number;
  repoId: number;
  question: string;
  pipeline: Pipeline;
  text: string;
  sources: Source[];
  steps: AgentStep[];
  retrieval?: RetrievalInfo;
  final?: AskResponse;
  error?: Error;
  streaming: boolean;
}

const MODES: { value: RetrievalMode; label: string }[] = [
  { value: "vector", label: "Vector (default)" },
  { value: "hybrid", label: "Hybrid (RRF)" },
  { value: "hybrid_rerank", label: "Hybrid + rerank (slow)" },
  { value: "keyword", label: "Keyword (FTS5)" },
];

const PIPELINES: { value: Pipeline; label: string }[] = [
  { value: "rag", label: "RAG (fast)" },
  { value: "agentic", label: "Agentic (tools, slower)" },
];

const EXAMPLES = [
  "How does indexing work, end to end?",
  "Where are the API routes defined?",
  "Which modules depend on the database layer?",
];

export function ChatView() {
  const router = useRouter();
  const params = useSearchParams();
  const repos = useAsync(() => api.listRepos(), []);
  const ready = (repos.data ?? []).filter((r) => r.current_snapshot_id != null);
  const repoId = Number(params.get("repo")) || ready[0]?.id;

  const [pipeline, setPipeline] = useState<Pipeline>("rag");
  const [mode, setMode] = useState<RetrievalMode>("vector");
  const [pathPrefix, setPathPrefix] = useState("");
  const [includeTests, setIncludeTests] = useState(true);
  const [question, setQuestion] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [selected, setSelected] = useState<number>();
  const [activeSource, setActiveSource] = useState<number>();
  const abortRef = useRef<AbortController | null>(null);
  const nextId = useRef(1);

  const busy = turns.some((t) => t.streaming);
  const shown = turns.find((t) => t.id === selected) ?? turns.at(-1);

  function patch(id: number, fn: (t: Turn) => Partial<Turn>) {
    setTurns((ts) => ts.map((t) => (t.id === id ? { ...t, ...fn(t) } : t)));
  }

  async function ask(q: string) {
    if (!repoId || !q.trim() || busy) return;
    const id = nextId.current++;
    setTurns((ts) => [
      ...ts,
      { id, repoId, question: q.trim(), pipeline, text: "", sources: [], steps: [], streaming: true },
    ]);
    setSelected(id);
    setActiveSource(undefined);
    setQuestion("");
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    try {
      await streamAsk(
        repoId,
        {
          question: q.trim(),
          pipeline,
          mode,
          stream: true,
          filters: { path_prefix: pathPrefix || null, include_tests: includeTests, languages: [], chunk_types: [] },
        },
        {
          onSources: (sources, retrieval) => patch(id, () => ({ sources, retrieval })),
          onToken: (text) => patch(id, (t) => ({ text: t.text + text })),
          onStep: (step) => patch(id, (t) => ({ steps: [...t.steps, step] })),
          onReset: () => patch(id, () => ({ text: "" })),
          onFinal: (final) => patch(id, () => ({ final, text: final.answer, streaming: false })),
        },
        ctrl.signal,
      );
    } catch (e) {
      const aborted = ctrl.signal.aborted;
      patch(id, () => ({ streaming: false, error: aborted ? undefined : (e as Error) }));
    } finally {
      abortRef.current = null;
    }
  }

  function cite(turn: Turn, n: number) {
    setSelected(turn.id);
    setActiveSource(n);
  }

  if (repos.error) return <ErrorNote error={repos.error} />;
  if (repos.data && ready.length === 0) {
    return (
      <Card>
        <p className="text-sm text-muted">
          No indexed repositories yet.{" "}
          <Link className="text-accent hover:underline" href="/repos">
            Import one
          </Link>{" "}
          first.
        </p>
      </Card>
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-3 text-sm">
        <Field label="Repository">
          <select
            value={repoId ?? ""}
            onChange={(e) => router.replace(`/chat?repo=${e.target.value}`)}
            className="rounded-md border border-line bg-panel px-2 py-1.5"
          >
            {ready.map((r) => (
              <option key={r.id} value={r.id}>
                {r.name}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Pipeline">
          <select
            value={pipeline}
            onChange={(e) => setPipeline(e.target.value as Pipeline)}
            className="rounded-md border border-line bg-panel px-2 py-1.5"
          >
            {PIPELINES.map((p) => (
              <option key={p.value} value={p.value}>
                {p.label}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Retrieval">
          <select
            value={mode}
            disabled={pipeline === "agentic"}
            title={pipeline === "agentic" ? "The agent chooses its own searches" : undefined}
            onChange={(e) => setMode(e.target.value as RetrievalMode)}
            className="rounded-md border border-line bg-panel px-2 py-1.5 disabled:opacity-40"
          >
            {MODES.map((m) => (
              <option key={m.value} value={m.value}>
                {m.label}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Path prefix">
          <input
            value={pathPrefix}
            disabled={pipeline === "agentic"}
            onChange={(e) => setPathPrefix(e.target.value)}
            placeholder="e.g. backend/app/"
            className="w-44 rounded-md border border-line bg-panel px-2 py-1.5 font-mono text-xs disabled:opacity-40"
          />
        </Field>
        <label className="flex items-center gap-1.5 pb-1.5 text-muted">
          <input
            type="checkbox"
            checked={includeTests}
            disabled={pipeline === "agentic"}
            onChange={(e) => setIncludeTests(e.target.checked)}
          />
          include tests
        </label>
      </div>

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_420px]">
        <div className="space-y-4">
          {turns.length === 0 && (
            <Card>
              <p className="mb-3 text-sm text-muted">
                Ask about the indexed code. Answers cite the retrieved sources; citations that don&apos;t match a
                source are removed, and the assistant says so when the code doesn&apos;t contain the answer.
              </p>
              <div className="flex flex-wrap gap-2">
                {EXAMPLES.map((ex) => (
                  <button
                    key={ex}
                    onClick={() => ask(ex)}
                    className="rounded-full border border-line px-3 py-1 text-xs hover:bg-foreground/5"
                  >
                    {ex}
                  </button>
                ))}
              </div>
            </Card>
          )}
          {turns.map((t) => (
            <TurnView
              key={t.id}
              turn={t}
              selected={shown?.id === t.id}
              onSelect={() => setSelected(t.id)}
              onCite={(n) => cite(t, n)}
            />
          ))}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              ask(question);
            }}
            className="sticky bottom-4 flex gap-2 rounded-lg border border-line bg-panel p-2 shadow-sm"
          >
            <textarea
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  ask(question);
                }
              }}
              rows={2}
              placeholder="Ask a question about this codebase…"
              className="min-h-[44px] flex-1 resize-none bg-transparent px-2 py-1 text-sm outline-none"
            />
            {busy ? (
              <button
                type="button"
                onClick={() => abortRef.current?.abort()}
                className="self-end rounded-md border border-line px-3 py-1.5 text-sm hover:bg-foreground/5"
              >
                Stop
              </button>
            ) : (
              <button
                type="submit"
                disabled={!question.trim() || !repoId}
                className="self-end rounded-md bg-foreground px-3 py-1.5 text-sm text-background disabled:opacity-40"
              >
                Ask
              </button>
            )}
          </form>
        </div>

        <div className="lg:sticky lg:top-4 lg:max-h-[calc(100vh-2rem)] lg:self-start lg:overflow-auto">
          <Card
            title={`${shown?.pipeline === "agentic" ? "Evidence" : "Sources"}${
              shown?.sources.length ? ` (${shown.sources.length})` : ""
            }`}
            actions={shown?.retrieval && <RetrievalTimings info={shown.retrieval} />}
          >
            {shown?.sources.length ? (
              <SourceList
                repoId={shown.repoId}
                sources={shown.sources}
                cited={shown.final?.citations.cited_sources ?? []}
                active={activeSource}
                onToggle={(n) => setActiveSource((a) => (a === n ? undefined : n))}
              />
            ) : (
              <p className="text-sm text-muted">
                {shown?.streaming ? (shown.pipeline === "agentic" ? "Investigating…" : "Retrieving…") : "Sources appear here."}
              </p>
            )}
          </Card>
        </div>
      </div>
    </div>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="flex flex-col gap-1">
      <span className="text-xs text-muted">{label}</span>
      {children}
    </label>
  );
}

function TurnView({ turn, selected, onSelect, onCite }: {
  turn: Turn;
  selected: boolean;
  onSelect: () => void;
  onCite: (n: number) => void;
}) {
  const f = turn.final;
  return (
    <section
      onClick={onSelect}
      className={`rounded-lg border bg-panel ${selected ? "border-accent/50" : "border-line"}`}
    >
      <div className="border-b border-line px-4 py-2.5 text-sm font-medium">{turn.question}</div>
      {turn.pipeline === "agentic" && <AgentTrace steps={turn.steps} streaming={turn.streaming} />}
      <div className="px-4 py-3">
        {turn.error ? (
          <ErrorNote error={turn.error} />
        ) : turn.text ? (
          <Answer text={turn.text} onCite={onCite} maxCite={turn.sources.length} />
        ) : (
          <p className="text-sm text-muted">{turn.streaming ? waiting(turn) : "Stopped."}</p>
        )}
      </div>
      {f && <AnswerMeta final={f} />}
    </section>
  );
}

function AnswerMeta({ final: f }: { final: AskResponse }) {
  const c = f.citations;
  const u = f.usage as { prompt_tokens?: number; completion_tokens?: number };
  return (
    <div className="flex flex-wrap items-center gap-2 border-t border-line px-4 py-2 text-xs text-muted">
      {f.abstained ? (
        <Badge tone="warn">abstained · {f.abstain_reason?.replaceAll("_", " ")}</Badge>
      ) : (
        <Badge tone={c.invalid.length ? "warn" : "ok"}>
          citations {c.valid}/{c.total}
          {c.invalid.length > 0 && ` · ${c.invalid.length} removed`}
        </Badge>
      )}
      {c.unknown_paths.length > 0 && (
        <Badge tone="bad">unknown file: {c.unknown_paths.join(", ")}</Badge>
      )}
      <span className="tabular-nums">{(f.latency_ms / 1000).toFixed(1)} s</span>
      {f.ttft_ms != null && <span className="tabular-nums">first token {(f.ttft_ms / 1000).toFixed(1)} s</span>}
      {u.prompt_tokens != null && u.prompt_tokens > 0 && (
        <span className="tabular-nums">
          {u.prompt_tokens} → {u.completion_tokens} tokens
        </span>
      )}
      {f.agent ? (
        <span>
          agentic · {f.agent.tool_calls} tool calls · {String((f.usage as { llm_calls?: number }).llm_calls ?? "?")} LLM
          calls
        </span>
      ) : (
        f.retrieval && <span>{f.retrieval.mode.replace("_", " + ")}</span>
      )}
    </div>
  );
}

function waiting(turn: Turn): string {
  if (turn.pipeline === "agentic") return turn.steps.some((s) => s.kind === "review") ? "Revising…" : "Investigating…";
  return turn.sources.length ? "Thinking…" : "Retrieving…";
}

function RetrievalTimings({ info }: { info: RetrievalInfo }) {
  const total = Object.values(info.timings_ms).reduce((a, b) => a + b, 0);
  const detail = Object.entries(info.timings_ms)
    .map(([k, v]) => `${k} ${Math.round(v)} ms`)
    .join(" · ");
  return (
    <span className="text-xs tabular-nums text-muted" title={detail}>
      {Math.round(total)} ms
    </span>
  );
}
