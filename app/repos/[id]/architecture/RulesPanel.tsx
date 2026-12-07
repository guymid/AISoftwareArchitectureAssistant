"use client";

import { useState } from "react";
import { Badge, Card, ErrorNote } from "@/app/_components/ui";
import { analysisApi, type Rule, type RuleCheck } from "@/lib/api/analysis";

const EXAMPLES = [
  "src/ui/** must not import src/db/**",
  "domain/** may only import domain/**",
  "backend/app/rag/** must not depend on fastapi",
];

/** Architecture fitness rules: checked on every re-index, and live here. */
export function RulesPanel({ repoId, rules, results, onChange }: {
  repoId: number;
  rules: Rule[];
  results: RuleCheck[];
  onChange: () => void;
}) {
  const [text, setText] = useState("");
  const [preview, setPreview] = useState<RuleCheck>();
  const [error, setError] = useState<Error>();
  const [busy, setBusy] = useState(false);
  const byText = new Map(results.map((r) => [r.rule, r]));

  async function run(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(undefined);
    try {
      await fn();
    } catch (e) {
      setError(e as Error);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-4">
      <Card title="Add a rule">
        <form
          className="flex flex-wrap gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            run(async () => {
              await analysisApi.addRule(repoId, text);
              setText("");
              setPreview(undefined);
              onChange();
            });
          }}
        >
          <input
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              setPreview(undefined);
            }}
            placeholder={EXAMPLES[0]}
            className="min-w-[320px] flex-1 rounded-md border border-line bg-background px-3 py-1.5 font-mono text-sm"
          />
          <button
            type="button"
            disabled={!text.trim() || busy}
            onClick={() => run(async () => setPreview(await analysisApi.checkRule(repoId, text)))}
            className="rounded-md border border-line px-3 py-1.5 text-sm hover:bg-foreground/5 disabled:opacity-50"
          >
            Check
          </button>
          <button
            type="submit"
            disabled={!text.trim() || busy}
            className="rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50"
          >
            Add rule
          </button>
        </form>
        <p className="mt-2 text-xs text-muted">
          Globs use .gitignore syntax. Forms: <code>&lt;glob&gt; must not import &lt;glob&gt;</code>,{" "}
          <code>&lt;glob&gt; may only import &lt;glob&gt;[, …]</code>, <code>&lt;glob&gt; must not depend on &lt;package&gt;</code>.
          Examples:{" "}
          {EXAMPLES.map((ex) => (
            <button key={ex} onClick={() => setText(ex)} className="mr-2 font-mono text-accent hover:underline">
              {ex}
            </button>
          ))}
        </p>
        <div className="mt-2">
          <ErrorNote error={error} />
        </div>
        {preview && <RuleResult result={preview} />}
      </Card>

      <Card title={`Rules (${rules.length})`}>
        {rules.length === 0 ? (
          <p className="text-sm text-muted">No rules yet. Rules are checked on every re-index and listed in the report.</p>
        ) : (
          <ul className="space-y-3">
            {rules.map((r) => {
              const res = byText.get(r.text);
              return (
                <li key={r.id} className="rounded-md border border-line p-3">
                  <div className="flex items-start justify-between gap-2">
                    <code className="text-sm">{r.text}</code>
                    <button
                      onClick={() => run(async () => { await analysisApi.deleteRule(repoId, r.id); onChange(); })}
                      className="text-xs text-muted hover:text-bad print:hidden"
                    >
                      Delete
                    </button>
                  </div>
                  {res && <RuleResult result={res} />}
                </li>
              );
            })}
          </ul>
        )}
      </Card>
    </div>
  );
}

function RuleResult({ result }: { result: RuleCheck }) {
  return (
    <div className="mt-2 text-sm">
      <Badge tone={result.passed ? "ok" : "bad"}>
        {result.passed ? "✓ passes" : `✗ ${result.violation_count} violation${result.violation_count === 1 ? "" : "s"}`}
      </Badge>
      {result.error && <span className="ml-2 text-xs text-bad">{result.error}</span>}
      {result.violations.length > 0 && (
        <ul className="mt-1.5 space-y-0.5 font-mono text-xs text-muted">
          {result.violations.map((v) => (
            <li key={`${v.src}>${v.dst}`}>
              {v.src} → {v.dst}
            </li>
          ))}
          {result.violation_count > result.violations.length && <li>… {result.violation_count - result.violations.length} more</li>}
        </ul>
      )}
    </div>
  );
}
