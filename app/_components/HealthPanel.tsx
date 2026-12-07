"use client";

import { api } from "@/lib/api/client";
import { useAsync } from "@/lib/hooks";
import { Badge, Card, ErrorNote } from "./ui";

type Comp = Record<string, unknown> & { ok?: boolean };

function Row({ name, comp, detail }: { name: string; comp: Comp | undefined; detail: string }) {
  const ok = comp?.ok;
  return (
    <div className="flex items-start justify-between gap-4 border-b border-line py-2.5 last:border-0">
      <div>
        <div className="text-sm font-medium">{name}</div>
        <div className="text-xs text-muted break-all">{detail}</div>
      </div>
      <Badge tone={ok === undefined ? "neutral" : ok ? "ok" : "bad"}>{ok === undefined ? "…" : ok ? "ok" : "down"}</Badge>
    </div>
  );
}

export function HealthPanel() {
  const { data, error } = useAsync(() => api.health(), [], 10_000);
  const c = (data?.components ?? {}) as Record<string, Comp>;
  const llm = c.local_llm;
  const or = c.openrouter;
  const ls = c.langsmith;
  return (
    <Card title="System health" actions={data && <Badge tone={data.ok ? "ok" : "bad"}>{data.ok ? "all good" : "degraded"}</Badge>}>
      <ErrorNote error={error && new Error(`Backend unreachable: ${error.message}. Start it with: npm run dev:api`)} />
      <Row name="SQLite" comp={c.database} detail={c.database ? String(c.database.error ?? `v${c.database.sqlite} · ${c.database.journal_mode}`) : ""} />
      <Row
        name="Local LLM (Unsloth)"
        comp={llm}
        detail={llm ? `${llm.model ?? ""} @ ${llm.base_url ?? ""}${llm.context_length ? ` · ${llm.context_length} ctx` : ""}${llm.error ? ` · ${llm.error}` : ""}` : ""}
      />
      <Row name="Embeddings" comp={c.embeddings} detail={c.embeddings ? `${c.embeddings.model} (${c.embeddings.loaded ? "loaded" : "lazy"})` : ""} />
      <div className="flex items-start justify-between gap-4 border-b border-line py-2.5">
        <div>
          <div className="text-sm font-medium">LangSmith tracing</div>
          <div className="text-xs text-muted">{ls ? `project ${ls.project}` : ""}</div>
        </div>
        <Badge tone={ls?.tracing ? "ok" : "neutral"}>{ls?.tracing ? "on" : "off"}</Badge>
      </div>
      <div className="flex items-start justify-between gap-4 py-2.5">
        <div>
          <div className="text-sm font-medium">OpenRouter (opt-in comparison runs)</div>
          <div className="text-xs text-muted">{or ? (or.key_present ? "key present" : "no key") : ""}</div>
        </div>
        <Badge tone={or?.enabled ? "warn" : "neutral"}>{or?.enabled ? "enabled" : "disabled"}</Badge>
      </div>
    </Card>
  );
}
