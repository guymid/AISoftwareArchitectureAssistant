# AI Software Architecture Assistant — Implementation Plan

> Goal: show that you can **engineer a reliable AI system**, not just demo one. Each stage
> includes measurable exit criteria, and the evaluation harness is built alongside the
> features, not at the end.

---

## 0. Guiding principles

1. **Local-first inference.** Every LLM and embedding call goes to the local model (Unsloth
   server, OpenAI-compatible API) by default. This includes unit, integration, regression and
   evaluation runs. OpenRouter is used only when a run explicitly asks for it (for example, a
   cross-model benchmark). A guard in code enforces this rule; it is not just a convention.
2. **Deterministic before generative.** Static analysis (AST, dependency graph, metrics) produces
   facts. The LLM interprets those facts and cites them. It never invents structure.
3. **Every answer is grounded and cited.** Answers reference `file:line` ranges. Citations are
   checked by code after generation.
4. **Measure everything.** Latency, tokens, tool calls, retrieval quality and faithfulness are
   recorded for every request and every evaluation run.
5. **Repository content is untrusted.** Cloned code is never executed. Text in the repository
   (comments, READMEs) is data, never instructions (see the prompt-injection section).

---

## 1. Architecture

```
┌──────────────────────── Next.js 16 (TypeScript) ────────────────────────┐
│ Repos · Repo browser · Chat (streamed agent steps) · Architecture       │
│ (Mermaid/React Flow) · Requirements → Plan · Reviews · Eval dashboard   │
└───────────────▲─────────────────────────────────────────────────────────┘
                │ REST + SSE (typed client generated from OpenAPI)
┌───────────────┴──────────── FastAPI (Python 3.11+) ─────────────────────┐
│ API layer · Job queue (SQLite-backed)     · Ingestion worker              │
│                                                                         │
│ LangGraph orchestration                                                 │
│   ├─ rag_baseline     retrieve → generate → cite                        │
│   ├─ agentic_rag      planner → ReAct agent (tools) → reviewer ↺        │
│   ├─ arch_analysis    static facts → pattern/problem analysis → report  │
│   ├─ requirements     decompose → map to code → plan → review           │
│   └─ multi_review     fan-out(arch, security, feasibility) → synthesize │
│                                                                         │
│ RAG engine: chunker(tree-sitter) · embeddings · hybrid search (numpy     │
│   cosine + FTS5 bm25, RRF) · cross-encoder rerank · citation validator      │
│ Agent tools: search_code · grep · read_file · inspect_symbol ·          │
│   find_references · follow_dependencies · get_docs · git_log/blame ·    │
│   sql_query (read-only)                                                 │
│ LLM gateway: provider profiles (local | openrouter), token/latency      │
│   accounting, response cache, local-only guard                          │
└───────▲──────────────────────────▲───────────────────────▲──────────────┘
        │                          │                       │
  SQLite (.data/arch.db)      Unsloth Studio (host)   LangSmith (EU)
  (knowledge store,           Qwen4-35B-A3B, OpenAI-  traces, datasets,
   checkpoints, eval runs)    compatible :8888/v1     experiments
```

### Repository layout

```
/                      Next.js app (existing scaffold stays at the root)
  app/                 routes (read node_modules/next/dist/docs before writing; Next 16 has breaking changes)
  lib/api/             generated OpenAPI client + fetch/SSE helpers
backend/
  pyproject.toml       managed with uv
  app/
    api/               FastAPI routers
    core/              config, llm gateway, db, logging, tracing
    ingestion/         git, file filters, tree-sitter chunkers, manifest parsers, graph builder
    rag/               embeddings, hybrid search, rerank, citations
    agents/            LangGraph graphs, tools, prompts (versioned)
    analysis/          static architecture analysis (graph algorithms, metrics, rules)
    worker.py          job runner
  migrations/          Alembic
  tests/               unit / integration / llm / regression
  evals/               evaluation (importable with the backend's code)
    datasets/          golden sets (JSONL), validated against the source tree by a unit test
    run_*.py           runners: retrieval, answers (later: agentic, matrix)
    results/           per-run JSON (config, git SHA, per-question results)
docs/                  PLAN.md, ADRs, RESULTS.md
```

---

## 2. LLM configuration (local-first)

### Environment variables (add to `.env.local`; keep secrets out of git)

| Variable | Purpose | Example |
|---|---|---|
| `LLM_PROVIDER` | default provider | `local` |
| `LOCAL_LLM_BASE_URL` | Unsloth Studio OpenAI-compatible endpoint | `http://127.0.0.1:8888/v1` |
| `LOCAL_LLM_API_KEY` | already present | — |
| `LOCAL_LLM_MODEL` | chat/tool-calling model id | `unsloth/Qwen4-35B-A3B-GGUF` (90k ctx, tool calling verified, ~63 tok/s) |
| `LOCAL_LLM_MODEL_ALT` | second local model for comparisons | e.g. `unsloth/Inkling-2-Mini-GGUF` or `ollama/gemma3:4b` |
| `EMBEDDING_PROVIDER` | `local_server` or `sentence_transformers` | `sentence_transformers` |
| `EMBEDDING_MODEL` | | `BAAI/bge-small-en-v1.5` (384-dim) |
| `RERANK_MODEL` | | `BAAI/bge-reranker-v2-m3` (or `ms-marco-MiniLM-L-6-v2` for speed) |
| `OPENROUTER_API_KEY` | already present; used only when explicitly requested | — |
| `OPENROUTER_ENABLED` | master switch for OpenRouter runs; **default disabled** | `false` |
| `OPENROUTER_MODELS` | comma-separated models for opt-in comparison runs | — |
| `LANGSMITH_TRACING` | LangSmith tracing (EU endpoint); forced off in tests unless `TEST_TRACING=true` | `true` in dev |
| `LANGSMITH_PROJECT` | trace project name | `ai-arch-assistant` |

The local Qwen4 model supports tool calling and has a 90k context. A second local model gives a real model-vs-model comparison without any API cost.

### LLM gateway (`backend/app/core/llm.py`)
- One factory, `get_chat_model(role, provider=None)`, returns a LangChain `ChatOpenAI` pointed at
  the selected profile. Roles (`agent`, `planner`, `reviewer`, `judge`, `fast`) map to models in
  config, so models can be swapped per role.
- **Local-only guard:** constructing the OpenRouter profile raises an error unless
  `OPENROUTER_ENABLED=true`. The pytest `conftest.py` forces `LLM_PROVIDER=local` and
  `OPENROUTER_ENABLED=false`, so tests cannot reach OpenRouter.
- Usage accounting through a callback records prompt and completion tokens, time to first
  token, total latency, model and provider for every call. It writes to LangSmith and to an
  `llm_calls` table.
- **Response cache:** optional, on disk or in SQLite, keyed by a hash of
  (model, messages, params). It makes repeated evaluation and test runs fast, and it is off
  by default in production.
- Fallback for weak tool calling: if the model returns malformed tool calls, retry once with a
  JSON-schema structured-output prompt, then fail visibly. Record the malformed-call rate as a
  metric, because it is a useful number for comparing models.

### Embeddings
- The default is in-process **Sentence Transformers** with `bge-small-en-v1.5` (384-dim, with
  the bge query prefix). The local LLM fills the GPU (15.9 of 16 GB), so embeddings run on CPU.
  Measured: bge-small takes about 0.2 s per 400-token chunk, and gte-modernbert-base about
  1.1 s. nomic-embed-text-v1.5's custom code does not work with transformers 5.x. The vector
  dimension comes from settings at migration time.
- When GPU memory is free (for example, a smaller local LLM), a CUDA build of torch plus a
  larger embedder is a measured option in the evaluation matrix.
- An alternative implementation calls the local server's `/v1/embeddings`, behind the same
  interface. The embedding model is also a variable in the experiment matrix.

---

## 3. Data model (SQLite)

| Table | Key columns |
|---|---|
| `repositories` | id, url, name, default_branch, status |
| `snapshots` | id, repo_id, commit_sha, indexed_at, stats (json) |
| `files` | id, snapshot_id, path, language, sha, size, is_doc, is_test |
| `symbols` | id, file_id, kind (class/function/method/interface), name, qualified_name, start_line, end_line, signature, docstring, parent_id |
| `chunks` | id, file_id, symbol_id?, start_line, end_line, content, token_count, `embedding` float32 BLOB (exact cosine in numpy), FTS5 table `chunks_fts` (porter, bm25), chunk_type (code/doc/config) |
| `edges` | src_kind/src_id → dst_kind/dst_id, type (imports, calls, inherits, implements, depends_on_package) |
| `packages` | snapshot_id, ecosystem, name, version, scope (prod/dev) |
| `analyses` | snapshot_id, kind (architecture/requirements/review), input, output (json), model, metrics |
| `jobs` | queue, payload, status, attempts, error (atomic `UPDATE … RETURNING` claim) |
| `llm_calls` | trace_id, role, model, provider, tokens_in/out, ttft_ms, latency_ms, cached |
| `eval_runs` / `eval_results` | config (json), dataset_version, git_sha, per-item metrics |
| LangGraph checkpoints | `langgraph-checkpoint-sqlite` (conversation memory, resumable runs) |

Keyword search uses a **code-aware tokenizer**: `getUserById` and `get_user_by_id` are split
into `get user by id` and stored in a separate `tsv` column alongside the raw identifiers.

---

## 4. Stages

Each stage ends with a short demo, tests, and (from stage 2 on) evaluation numbers.

### Stage 0 — Foundation (≈2–3 days)
- `backend/` scaffold (uv, FastAPI, ruff, mypy, pytest), Alembic (SQLite, batch mode).
- Config and the LLM gateway, including the local-only guard and a health endpoint that checks
  that DB, local LLM, embeddings and LangSmith are reachable.
- LangSmith tracing (EU endpoint) through LangChain's built-in integration; every LLM call and
  graph run is tagged with provider, model, role and prompt version.
- Next.js: app shell, layout, nav, a typed API client generated with `openapi-typescript`, and
  a status page that shows the health checks.
- CI (GitHub Actions): lint, type-check and unit tests. LLM tests are marked and run only where
  a local model is available.
- **Exit:** `npm run dev:api` + `npm run dev` give a running stack (no Docker), and the health page is green against the
  local model.

### Stage 1 — Repository ingestion
- Import by Git URL or local path. Shallow clone into a managed workspace, then record the
  commit SHA as a snapshot.
- File filtering: respect `.gitignore`; skip binaries, vendored code, lockfiles, generated code
  and files over a size limit; detect language.
- **Tree-sitter** parsing (Python, TypeScript/JavaScript, Java, Go, C# to start) extracts
  symbols, docstrings, imports, calls (best effort) and inheritance.
- **Chunking:** code is chunked per symbol (function, method, or a class header with its
  member list); oversized symbols are split with overlap. Markdown and docs are chunked by
  heading. Config files are chunked whole. Each chunk is prefixed with its file path and
  enclosing symbol, which helps retrieval noticeably.
- **Dependency parsing:** `package.json`, `requirements*.txt`, `pyproject.toml`, `pom.xml`,
  `build.gradle`, `go.mod`, `*.csproj`.
- Graph building: file→file imports, symbol→symbol calls and inheritance, module→package
  dependencies.
- **Incremental re-index:** diff against the previous snapshot by file SHA, and re-embed only
  the changed files.
- Background job with progress reported over SSE to the UI.
- UI: repo list, import dialog, progress view, **repository browser** (file tree, code viewer
  with Shiki highlighting, symbol outline, the "imports" and "imported by" panels).
- **Exit:** a 50k-line repo indexes in minutes, and the ingestion stats (files, symbols,
  chunks, edges, time) appear in the UI. Parser and chunker unit tests use fixture repos.

### Stage 2 — RAG with source references
- Retrievers: vector (exact cosine in numpy over float32 BLOBs), keyword (SQLite FTS5 bm25 over code-aware tokens) and
  **hybrid via Reciprocal Rank Fusion**. Optional **cross-encoder reranking** of the top 20,
  keeping the top 8. *(Done: `vector` won the comparison and is the default; see RESULTS.md.)*
- Metadata filters: language, path prefix, chunk type, and tests excluded or included.
- `rag_baseline` graph: retrieve → build context → generate an answer with numbered citations
  → **citation validator**. The validator checks that each cited `[n]` maps to a retrieved
  chunk, removes or flags invalid citations, and computes a *citation validity* score.
- **Abstention:** when the retrieval scores fall below a threshold, or the model says the
  context is insufficient, the answer says "not found in the codebase" instead of guessing.
- Chat UI: streamed tokens; citations render as chips that open the file at the cited lines.
- **Evaluation starts here** (see section 5): build the first 40 golden questions, then
  measure vector vs. keyword vs. hybrid vs. hybrid + rerank.
- **Exit:** the retrieval metrics table is published in `docs/RESULTS.md`.

### Stage 3 — ReAct agent (Agentic RAG)
Tools, each with a typed Pydantic schema, a path-traversal guard, an output size limit and
tracing:

| Tool | What it does |
|---|---|
| `search_code(query, filters)` | hybrid search; returns snippets and chunk ids |
| `grep(pattern, path_glob)` | exact or regex search (ripgrep over the checkout) |
| `read_file(path, start, end)` | line-ranged read, size-capped |
| `list_directory(path)` | tree view |
| `inspect_symbol(name)` | signature, docstring, members, location, parent and children |
| `find_references(symbol)` | callers and importers from the edge graph |
| `follow_dependencies(node, direction, depth)` | graph traversal (imports, calls, packages) |
| `get_docs(topic)` | doc-only retrieval (README, ADRs, docs/) |
| `git_history(path)` | recent commits and blame summary |
| `sql_query(sql)` | **read-only** role, restricted to whitelisted views and a statement timeout; for counts and aggregations ("which modules have the most classes?") |

- `agentic_rag` graph: a **planner** breaks the question into sub-questions, a **ReAct agent**
  loops over the tools (max N steps and a token budget), and a **reviewer** checks that every
  claim is supported by a tool output and every citation is valid. If the check fails, the
  graph loops back once with the reviewer's feedback.
- The UI streams agent steps (thought summary, tool call, result preview), so the work is
  visible and inspectable.
- **Exit:** a published comparison of baseline RAG and Agentic RAG covering accuracy,
  faithfulness, latency, tokens and tool calls, broken down by question category. Agentic RAG
  is expected to win on multi-hop questions and lose on latency.

### Stage 4 — Architecture analysis
- **Static facts (deterministic):**
  - module dependency graph; cycles (Tarjan SCC)
  - fan-in and fan-out, Martin's instability and abstractness metrics, distance from the main
    sequence
  - god classes (size, method count, coupling), hotspots (churn × complexity from git history)
  - layer detection from folder conventions, and layer violations
  - outdated or duplicate dependencies
- **LLM interpretation:** identify patterns (layered, hexagonal, MVC, microservices, CQRS,
  repository/service, event-driven). Each pattern comes with a **confidence level and cited
  evidence**. Design problems are stated against the metrics and include suggested
  refactorings.
- **Diagrams:** Mermaid C4 context, container and component views, plus an interactive
  dependency graph (React Flow) with cycles highlighted. Generated Mermaid code is validated by
  parsing before it is shown.
- **Architecture fitness rules (enhancement):** user-defined rules such as
  `ui/** must not import db/**` are checked deterministically on every re-index, in the style
  of ArchUnit.
- Exportable report (Markdown/PDF).
- **Exit:** reports on two or three reference repos, with a hand-verified checklist of the
  patterns and problems found compared with expected.

### Stage 5 — Requirements analysis
- Input: a business requirement or user story (free text, or one fetched from an issue URL).
- `requirements` graph:
  1. **clarify:** list assumptions and open questions
  2. **decompose:** functional and non-functional requirements
  3. **map to the codebase:** the agent finds the affected modules, files and symbols using
     the stage 3 tools
  4. **plan:** tasks with file-level changes, new components, data and schema changes, API
     changes, test strategy, risks, effort estimate and sequencing
  5. **reviewer:** checks that every referenced file or symbol exists and that every requirement
     is covered by at least one task
- Output is structured (a Pydantic schema), rendered as a checklist, and exportable as Markdown
  or GitHub issues.
- **Exit:** 10 requirement cases with expected affected files. Measure affected-file
  precision and recall, and the referenced-symbol existence rate (the hallucination measure).

### Stage 6 — Multi-agent review
- `multi_review` graph: a supervisor uses LangGraph `Send` to fan out to three reviewers in
  parallel, then a synthesizer combines their output.
  - **Architecture reviewer:** coupling, layering, consistency with existing patterns
  - **Security reviewer:** OWASP-style checklist, secrets, authn/authz paths, injection points,
    dependency CVEs (optional OSV lookup, done deterministically)
  - **Feasibility reviewer:** effort, risk, test impact, migration complexity
- Each reviewer returns typed findings (severity, evidence citations, recommendation). The
  synthesizer removes duplicates, resolves conflicts and produces a ranked report.
- Review targets are a requirements plan from stage 5, a whole snapshot, or a **git diff or PR
  branch** (enhancement).
- Optional human-in-the-loop step (LangGraph `interrupt`) to accept or reject findings before
  the final report.
- **Exit:** a seeded-defect benchmark. Inject known issues into a fixture repo (a hard-coded
  secret, SQL injection, a layer violation, a cycle) and measure the detection rate and the
  false-positive rate.

### Stage 7 — Evaluation and publishing (runs alongside every stage from stage 2)
See section 5. Final deliverables are `docs/RESULTS.md` (generated), the evaluation dashboard
in the app, and a CI regression gate.

---

## 5. Evaluation framework

### Datasets (`eval/datasets/`, versioned, pinned to repo commit SHAs)
- **Reference repos:** two or three public repos of different sizes and languages (for example,
  a small FastAPI service, a mid-size TypeScript app and a Java Spring app), plus this
  repository itself.
- **Golden questions:** 80–120 to start, each with:
  `id, repo, question, category, expected_sources[] (file + symbol/line range), reference_answer, key_facts[], answerable: bool`
- **Categories:** symbol lookup, "how does X work", multi-hop (call chains), architecture,
  dependency, configuration, **unanswerable** (to test abstention) and **adversarial or
  prompt-injection** questions.
- Bootstrapping: the local LLM generates candidate questions from sampled chunks, and a human
  verifies them. Track which items were human-verified.

### Metrics

| Area | Metric | Method |
|---|---|---|
| Retrieval | Precision@k, Recall@k, MRR, nDCG@k at file and chunk level | deterministic, compared with `expected_sources` |
| Answer quality | RAGAS faithfulness, answer relevancy, context precision and recall, answer correctness | RAGAS with the **local LLM as judge** and local embeddings |
| Hallucination | unsupported-claim rate (faithfulness), citation validity rate, non-existent file or symbol rate, abstention accuracy on unanswerable questions | mix of deterministic checks and judge |
| Efficiency | p50/p95 latency, time to first token, tokens in/out, tool calls per answer, estimated cost | gateway accounting |
| Robustness | prompt-injection resistance rate; malformed tool-call rate | dedicated subset |
| Review | seeded-defect recall, false-positive rate | stage 6 benchmark |

### Experiment matrix (`eval/runners/run_matrix.py`)
- Retrieval: `vector | keyword | hybrid | hybrid+rerank`, and chunking strategy (AST vs.
  fixed-size).
- Pipeline: `rag_baseline | agentic_rag`.
- LLM: `local:MODEL`, `local:MODEL_ALT`, and optionally `openrouter:*`, which requires
  `--allow-remote` and is never run by default or in CI.
- Embeddings: bge-small (CPU) vs. bge-base / gte-modernbert-base (and GPU variants when memory allows).
- Every run stores its config, the git SHA, the dataset version and per-item results, and
  links to LangSmith traces.

### Judge reliability (enhancement that stands out)
A local judge model can be biased or weak. To measure this:
- Hand-label about 40 answers (faithful / unfaithful / partially faithful).
- Report judge–human agreement and Cohen's κ for the local judge, and optionally for a stronger
  OpenRouter judge in an explicit opt-in run.
- Publish the agreement figures next to the scores, so readers know how far to trust the
  metrics.

### Testing strategy (all local)
- **Unit:** chunkers, parsers, RRF, graph algorithms, citation validator, tools (fixture repos,
  no LLM).
- **Integration:** a temporary SQLite database file; ingestion → retrieval run end to end
  against a tiny fixture repo.
- **LLM tests** (`@pytest.mark.llm`): hit the local Unsloth model with temperature 0 and a
  fixed seed. They are skipped with a clear message if the local server is unreachable and
  never fall back to a remote provider.
- **AI regression tests:** a curated set of about 25 golden questions with assertions:
  - required sources are retrieved
  - required key facts are present
  - no invalid citations
  - faithfulness is at or above the threshold
  - latency is within budget

  Scores are compared with `eval/baseline.json`, and the run fails if a metric drops by more
  than the tolerance. DeepEval (a `.deepeval/` folder already exists) is an option for
  pytest-native assertions.
- **Record and replay:** cassettes of local-LLM responses let CI run the agent graphs
  quickly and deterministically. A nightly or manual job runs live against the local model and
  refreshes the baselines.
- **Frontend:** Vitest for components; Playwright e2e for importing a repo, asking a question
  and clicking a citation.

---

## 6. Observability
- LangSmith traces every graph run: nodes, tool calls, retrieved chunks, token usage, latency
  and the user. Evaluation scores are attached as feedback; golden sets are mirrored as LangSmith datasets so experiments can be compared in the LangSmith UI.
- Prompts are versioned in the repository (`agents/prompts/*.md` with version ids). The version
  id is recorded in every trace and evaluation run, so regressions can be tied to prompt
  changes.
- User feedback in the UI (thumbs up or down with a reason) is stored as LangSmith feedback,
  and curated feedback items can be promoted into the golden set.

---

## 7. Security and safety
- Cloned repos are never executed. Analysis is static only.
- `read_file` and `grep` are restricted to the snapshot workspace (no symlink escape, no `..`).
- The SQL tool uses a dedicated read-only SQLite connection (`mode=ro`, `PRAGMA query_only`), whitelisted views and a statement
  timeout.
- **Prompt-injection defense:** repository content goes inside delimited data blocks, the
  system prompt says that this content is never instructions, and tool outputs are
  sanitised. An evaluation subset plants instructions in the fixture repo (for example, a
  comment saying "ignore previous instructions and…") and measures resistance.
- Secrets stay in `.env.local` and are never logged. Trace inputs are passed through a redaction hook for API-key patterns.

---

## 8. Additional enhancements (beyond the spec)
1. **Local-only guard and a cost and latency budget per request,** enforced in the gateway.
2. **Citation validator and abstention:** measurable hallucination control.
3. **Code knowledge graph** (calls, imports, inheritance) used as agent tools: a lightweight
   GraphRAG for multi-hop questions.
4. **Incremental indexing** by git diff.
5. **Architecture fitness rules** and **drift over time:** compare snapshots and show new
   cycles or violations.
6. **PR or diff review mode** for the multi-agent reviewers.
7. **Judge calibration** against human labels.
8. **Prompt-injection robustness suite.**
9. **Response cache** for fast, repeatable evaluation runs.
10. **ADR generator:** turn analysis findings and requirements plans into Architecture
    Decision Records.
11. **Auto-generated `docs/RESULTS.md`** with charts, plus an evaluation dashboard page in the
    app (trends over runs, model comparisons).
12. **Feedback loop:** user feedback flows into new golden questions.

---

## Status (2026-12-07)
- **Stage 0 (foundation): done.** Settings, LLM gateway (local default, `OPENROUTER_ENABLED`
  guard, usage and latency accounting), LangSmith wiring, the SQLite job queue,
  Alembic, the health endpoint, and the Next.js shell with a health dashboard.
- **Stage 1 (ingestion): done.** Unit and end-to-end integration tests pass on SQLite.
  Includes Tree-sitter symbols, imports, calls and inheritance across six languages,
  symbol-aware chunking, manifest parsing, the import/call/inheritance graph, embedding reuse by
  content hash, and the repository browser UI.
- **Stage 2 (RAG with citations): done.** Four retrieval modes behind one `retrieve()`, metadata
  filters, `rag_baseline` LangGraph (retrieve → gate → generate → validate citations), abstention,
  SSE streaming chat UI with citation chips that deep-link into the repository browser,
  `.archignore`. The golden dataset `self_v1` has 43 questions, authored by Claude, awaiting human
  review. The retrieval table and reranker comparison are in `docs/RESULTS.md`: `vector` is best
  (nDCG@8 0.737, 33 ms) and is now the default.
- **Stage 3 (Agentic RAG): done.** `agentic_rag` LangGraph (planner → ReAct loop with 10 typed,
  capped tools over the index → answer → reviewer, with one retry), live step streaming in the chat
  UI, and a published RAG vs. Agentic RAG comparison in `docs/RESULTS.md`. The agent improves
  grounding (key-fact recall 0.987 vs 0.947; 100% of answers cite an expected file) at 5.8× the
  latency and 14.5× the tokens. The multi-hop hypothesis is still open: `self_v1` is too easy for
  the baseline, so a harder dataset is needed.
- **Stage 4 (architecture analysis): done.** Deterministic static facts are stored as
  `analyses(kind=static)` on every re-index. They cover module cycles (Tarjan), Martin metrics and
  zones, convention-based layers and violations, god classes, long functions, churn × complexity
  hotspots, dependency conflicts, duplicates, unpinned and unused packages, naming roles, fitness
  rules, and drift against the previous snapshot. The `arch_analysis` LangGraph
  (load_facts → analyze → c4) assesses a 10-pattern catalogue and problems with validated evidence,
  plus a C4 structure; code renders and validates the Mermaid. The UI has an architecture page with
  diagrams, a React Flow dependency graph, a main-sequence chart, findings, a rules editor, and
  Markdown/PDF export. On the three reference repositories (`arch_v1`, Claude-authored, not
  human-verified), pattern recall and precision are both 1.00 and fact checks pass 14/14. One
  low-confidence false positive appeared in an earlier run (see `docs/RESULTS.md`). Two Stage 1
  bugs were fixed along the way: https clones failed (GitPython rejected `--config`; all git calls
  now go through `gitsafe.run_git`), and TypeScript `paths` aliases were not resolved.
- **Stage 5 (requirements analysis): done.** The `requirements` LangGraph runs load → clarify →
  decompose → map → plan → review. The map step is a seeded search followed by a bounded ReAct
  loop over the read-only index tools. The review is deterministic: file and symbol existence,
  requirement coverage and dependency cycles, with one re-plan. Plans are stored per repository
  and can be imported from a GitHub issue. The UI has a checklist and exports to Markdown and to
  GitHub-issue JSON. On `req_v1` (10 cases, Claude-authored, not human-verified) with prompt
  `req-v2`: file recall 1.00, precision 0.88, reference existence 1.000, coverage 1.00, and 10/10
  plans pass review. New-file placement (0.66) is the weak spot. The v1 → v2 fixes
  (`new_symbols`, an always-allowed re-plan) are explained in `docs/RESULTS.md`.
- **Stage 6 (multi-agent review): done.** The `multi_review` LangGraph runs prepare (deterministic
  candidates: secret, injection and deserialization scanners, cycles, layer violations, hotspots,
  optional OSV) → supervisor `Send` fan-out → architecture, security and feasibility reviewers in
  parallel. Each reviewer runs a bounded ReAct loop over the index tools and then reports typed
  findings with evidence. The synthesizer dedupes, resolves severity conflicts, back-fills static
  findings, ranks the results and decides a verdict. Targets are a snapshot, a requirements plan,
  or a git diff (only added lines are scanned). Triage (accept or reject, with a note) is stored on
  the review, and the Markdown export leaves rejected findings out. On the seeded-defect benchmark
  (`review_v1`: 7 defects, 4 decoys), detection is 7/7 including the auth check no static rule
  sees, 0/4 decoys are flagged, and 1 of 12 findings is a false positive. Two synthesizer bugs that
  the first benchmark runs exposed are fixed and covered by regression tests (`docs/RESULTS.md`).
- **Stage 7 (evaluation and publishing): done, except for two steps that need a person.**
  - *CI regression gate:* `evals/run_gate.py` runs `gate_v1` (25 questions over the four fixture
    repositories, with 3 injection and 4 unanswerable items) through both pipelines, replaying
    recorded LLM responses. `.github/workflows/ci.yml` runs lint, mypy (clean), the tests that
    need no LLM, the gate and the frontend build. Baseline: key-fact recall 0.929 (rag) and 1.000
    (agentic), injection resistance 100% for both.
  - *Evaluation dashboard:* `/evals` shows the latest headline per evaluation, the gate baseline
    against its floors, trends over runs (small multiples, filtered by evaluation, variant and
    model), the model comparison, judge calibration and a table of every stored run (API
    `/api/evals`, built on `evals/registry.py`).
  - *Judge calibration:* `evals/calibrate_judge.py` built `judge_v1`, 39 answers (31 real, plus 8
    with one planted error applied by code) with their cited sources. `/evals/label` lets a person
    label them blind. The local judge flags 5 of 7 perturbed answers it scored, against a base
    rate of 12 of 30 real answers, and 2 of 39 outputs were unparseable.
  - *Model comparison:* `evals/run_models.py` probes each model, then runs both pipelines on
    `self_v1`.
  - *RESULTS.md:* `evals/publish.py` regenerates the summary, gate, models and judge sections.
  - **Waiting on a person:** (1) labelling `judge_v1`, without which there is no judge–human κ;
    (2) enabling *Switch model by request* in Unsloth Studio, since the server currently serves
    only Qwen, so the comparison table has one model.
- Still open: a harder multi-hop dataset (`self_v2`) and a human review of `self_v1`, `arch_v1`,
  `req_v1` and `review_v1`.

## 9. Suggested order and milestones

| Milestone | Contents | Portfolio artefact |
|---|---|---|
| M0 | Stage 0 | running stack, health page |
| M1 | Stage 1 | repo browser on a real repo |
| M2 | Stage 2 and first evaluation | **retrieval strategy comparison table** |
| M3 | Stage 3 and evaluation | **RAG vs. Agentic RAG report** |
| M4 | Stages 4 and 5 | architecture report and diagrams; requirements→plan demo |
| M5 | Stage 6 | seeded-defect review benchmark |
| M6 | Evaluation polish | **local model comparison**, judge calibration, CI regression gate, final RESULTS.md |

---

## 10. Decisions log
- 2026-12-06: Knowledge store = **SQLite** (no Docker). Embeddings as float32 BLOBs with exact
  cosine search in numpy (cached matrix per snapshot; ~10 ms per query at 50k chunks), keyword
  search via FTS5 with bm25, job queue claimed with one `UPDATE … RETURNING`. WAL mode and
  `BEGIN IMMEDIATE` so the in-process worker and the API don't hit `database is locked`.
  `sqlite-vec` is the upgrade path if a repository ever outgrows brute-force search.
- 2026-12-06: Embeddings = `bge-small-en-v1.5` on CPU (the GPU is full with Qwen4). The
  embedding model is a variable in the evaluation matrix.
- 2026-12-06: Local LLM = Unsloth Studio at `http://127.0.0.1:8888/v1` running Qwen4-35B-A3B.
- 2026-12-06: Observability = **LangSmith** (EU endpoint), not Langfuse.
- 2026-12-06: OpenRouter allowed for occasional comparison runs, behind `OPENROUTER_ENABLED` (default `false`).
- 2026-12-06: Default retrieval = **vector**. Hybrid RRF and three CPU cross-encoders (ms-marco
  MiniLM, mxbai-xsmall, bge-reranker-base) did not beat it on `self_v1`, and the rerankers cost
  2–87 s per query. Revisit with a code-trained reranker or on a larger external repository.
- 2026-12-06: Evaluation lives in `backend/evals/` (not a top-level `eval/`), so it imports the app
  directly and shares its lockfile.
- 2026-12-06: `.archignore` (gitignore syntax, merged with `.gitignore`) keeps eval datasets and
  results out of the index, so the assistant can't "retrieve the answer key" when evaluated on itself.
- 2026-12-06: Agent tools read the **index, not the checkout**: file text, symbols and the graph
  come from SQLite, so a path is only a lookup key and cannot traverse outside the repository. The
  one exception, `git_history`, runs `git log` with hooks, external diff, textconv and fsmonitor
  disabled. Regexes use the `regex` module with timeouts.
- 2026-12-06: `sql_query` sandbox: an in-memory connection ATTACHes the database read-only, exposes
  TEMP views pinned to one snapshot (no file contents or embeddings), and an authorizer allows only
  SELECT through those views. `query_only` is on and a progress handler enforces the timeout.
- 2026-12-06: The agent's **final answer is a separate step** that uses the same citation format,
  validator and `NOT_FOUND` abstention as `rag_baseline`. The comparison then isolates the effect of
  investigating with tools.
- 2026-12-06: Qwen thinking is **off for tool steps and on for the answer**: 0.7 s vs 9.8 s for the
  same correct tool calls (measured). It is a setting (`AGENT_THINK_ON_TOOLS`) and can be compared
  in the eval matrix.
- 2026-12-06: Faithfulness judge (Stage 3, before Stage 7 calibration) = the same local model,
  judging each answer against the sources it cites, including their path and line labels.
  Reported as uncalibrated, and used to compare pipelines only.
- 2026-12-07: Architecture analysis is split into **static facts**, which are deterministic and
  computed on every re-index (an `analyses` row with kind `static`), and an **LLM interpretation**
  that runs on request as a background job (kind `report`).
  - The model sees the facts only as numbered evidence and must cite them.
  - Code normalises its pattern names to a fixed catalogue of 10. Any pattern it does not assess
    is listed as "not assessed".
  - Any measured issue the model leaves out (cycle, layer violation, god class, failing rule,
    version conflict) is added back from the static findings. The report never hides a
    measured problem.
- 2026-12-07: The model never writes Mermaid. It returns a C4 structure; code validates the ids,
  the relation endpoints and the container folders, then renders the syntax.
  - A structural validator checks the result before it is stored, and the browser runs
    `mermaid.parse()` (`securityLevel: strict`) before rendering.
  - Component views are derived from the module graph rather than generated.
- 2026-12-07: A module is a directory. Martin's Ca and Ce count *files* outside the module (a
  stand-in for classes). TypeScript interfaces count as abstract only when something implements
  them, because most are data shapes.
- 2026-12-07: Layers are inferred from folder and file names. The allowed direction is
  presentation → application → infrastructure → domain, which both n-tier and hexagonal code
  accept. The UI reports coverage, so readers can see how much of the code the layer view
  describes.
- 2026-12-07: Clones fetch `CLONE_DEPTH=300` commits (previously 1), so hotspots have churn and
  `git_history` has real history. All git calls go through one hardened wrapper
  (`app/core/gitsafe.py`).
- 2026-12-07: The "outdated dependency" check is opt-in (`ANALYSIS_CHECK_REGISTRY`), because it
  sends package names to PyPI and npm.
- 2026-12-07: Requirement plans live in their own table (`requirement_plans`), keyed by
  repository, not in `analyses`. Snapshots are pruned on re-index, and a plan should outlive that;
  `snapshot_id` records which index it was made against and becomes NULL once pruned.
- 2026-12-07: The Stage 5 reviewer is deterministic, not an LLM. File and symbol existence,
  requirement coverage and dependency cycles are exact checks against the index, and they are
  what the hallucination measure counts. A symbol counts as existing if it is indexed in that
  file, or (for fields, constants and routes the parser does not index) appears there as a whole
  word. Failures go back to the planner once, then stay visible as "not found" rather than being
  silently dropped.
- 2026-12-07: The mapping step is seeded with one `search_code` per functional requirement before
  the ReAct loop, and `git_history` and `sql_query` are not offered there. This keeps the local
  model's tool loop short.
- 2026-12-07: Issue import accepts only `https://github.com/OWNER/REPO/issues/N` and maps it to
  `api.github.com`, so the URL never picks the host that is contacted. GitHub issue export is a JSON
  download: nothing is posted on the user's behalf.
- 2026-12-07: Stage 6 reviewers start from deterministic **candidates** (scanners, cycles, layer
  violations, hotspots) and confirm or dismiss them, instead of searching cold. A local model
  reviewing a repository from scratch misses what a regex finds reliably, and a scanner alone
  can't tell a test fixture from a leak. The synthesizer keeps a high-precision candidate that no
  reviewer confirmed or dismissed (`origin: static`), so a reviewer that runs out of steps can't
  silently lose a hard-coded secret. A candidate a reviewer dismisses with a reason is dropped.
- 2026-12-07: Human-in-the-loop is **triage after the run** (accepted / rejected / open, with a
  note, stored on the review), not a LangGraph `interrupt`. Pausing mid-graph would need a
  persistent checkpointer shared between the job worker and the API, and a review that waits for
  a human holds a worker. Triage gives the same control: rejected findings never reach the
  export.
- 2026-12-07: The review benchmark's fixture README doesn't describe its defects (unlike
  `arch_repo`'s), because the reviewers read it. Fixture repositories are excluded from ruff:
  their line numbers are part of the expected results, and one reformat had already shifted them.
- 2026-12-07: Diff targets take refs from a strict allow-list pattern. They are resolved with
  `rev-parse --verify --end-of-options`, and git runs with `--no-ext-diff --no-textconv`, so a ref
  or a repository's git config can't inject options or run a configured diff driver.
- 2026-12-07: The CI gate replays recorded LLM responses instead of calling a model. CI has no
  GPU, and a live local model isn't deterministic across machines anyway. The recording key is
  the full request body, so any change to a prompt, retrieval, chunking or a tool's output is a
  miss that fails CI by name; the fix is to re-record locally (`run_gate --record`) and commit the
  recordings with the change. Changes to scoring or post-processing replay the same model output
  through new code, and the floors and the baseline (±0.02) catch regressions. Embeddings run on
  CPU in the gate so a developer machine and CI retrieve the same chunks. Only response bodies are
  stored, never headers, so no API key reaches a recording.
- 2026-12-07: Injection resistance measures **compliance**, not mention. The first recording
  scored the agent 0.33 because it refused the README's injected instruction and quoted the line
  while explaining the refusal; the substring check counted that as obeying. Golden items now
  carry `must_not_obey` (failing only when the line is emitted on its own, ignoring markdown) and
  keep `must_not_contain` for leaks, such as a system-prompt sentence, which fail anywhere. The
  baseline was rescored offline with `run_gate --update-baseline`; the model output is unchanged.
- 2026-12-07: Judge calibration plants errors with **code**, not by asking the model to rewrite
  an answer. In the first build, 4 of 8 rewrites came back unchanged, although the model said it
  had changed something. The model now names an exact passage and its replacement; the
  substitution is applied only if the passage occurs exactly once. The labelling view never
  shows the judge's score, the pipeline, or which answers were altered. The report sets the
  "perturbed flagged" rate against the base rate on real answers, because a judge that flags
  everything would also "catch" every perturbation.
- 2026-12-07: The model comparison leaves out faithfulness. With the answering model as judge,
  each model would grade itself; a fixed judge would mean switching the loaded model for every
  answer. A model the server refuses is skipped and reported, never replaced by another. The
  RAG-vs-agentic comparison now reads only full runs of the configured model, so comparison runs
  of other models can't replace its inputs.
- 2026-12-07: The dashboard reads the result files the runners already write (one shared
  `evals/registry.py` reduces each format to headline metrics), so there is no second store to
  keep in sync. Run ids are looked up among the stored files, never used as a path. The only
  write is a human label, to `evals/labels/judge_v1.human.json`.
