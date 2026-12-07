# Architecture report: self

Commit `working tree` · 86 code files, 13659 lines, 20 modules · languages: python 55, tsx 25, typescript 4, javascript 1, css 1

## Summary

The system is a two-tier product: a Next.js App Router frontend (app/ 26 files, lib/ 3 files) that talks to a single FastAPI backend (backend/ 55 files, 10538 lines) over a proxied /api [1][2][11]. The backend is organised into subpackages api, core, ingestion, rag, analysis, agents plus evals/migrations/scripts [2], and the frontend into route features app/chat, app/repos, app/repos/[id]/architecture [2]. Dependency direction is mostly sane at the edges — presentation → infrastructure with 0 reported layer violations [4] — but inside backend/app every subpackage imports the root package and each other, producing a strongly connected component of 6 modules and roughly 20 cycle-flagged module edges [3][5]. The shared kernel backend/app/core is a classic zone of pain (I=0.0, A=0.0, D=1.0, Ca=25, Ce=0) with config.py at fan-in 23, models.py at 19 and db.py at 15 [6]. There are no god classes but 14 functions ≥80 lines, led by ChatView (244), the initial migration upgrade (200) and report.render (154) [7], and ingestion/pipeline.py is the highest fan-out file (12) [6].

## Architectural patterns

| Pattern | Present | Confidence | Evidence | Rationale |
|---|---|---|---|---|
| pipeline | yes | high | [2] Directory tree (code files, depth ≤ 3); [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence; [7] God classes and long functions; [11] README.md | backend/app/ingestion is a dedicated 2002-line pipeline package whose run_ingestion (113 lines) is the highest fan-out file (12) [2][6][7], and the README documents distinct RAG vs Agentic chat pipelines plus an ingestion stage chain [11]. |
| layered | yes | medium | [2] Directory tree (code files, depth ≤ 3); [4] Layers and layer violations; [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence | A real presentation tier (app/, lib/api) sits above an infrastructure tier (backend/app/core), and the layer tool reports 0 violations against presentation → application → infrastructure → domain [4]. But naming-based assignment covers only 15% of files and no application layer exists, so the layering is shallow rather than enforced. |
| modular_monolith | yes | medium | [2] Directory tree (code files, depth ≤ 3); [3] Module dependency graph (directory → directory, number of file imports); [5] Dependency cycles (Tarjan SCC) | One deployable is split into feature-ish modules (backend/app/{ingestion,rag,analysis,agents}, app/chat, app/repos) [2], but the boundaries are not real vertical slices: they form a 6-module cycle with ~20 cyclic edges [3][5]. |
| service_layer | yes | low | [3] Module dependency graph (directory → directory, number of file imports); [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence | The presentation package backend/app/api (Ca=1, Ce=15) delegates to analysis/rag/agents modules that hold the logic [3][6], but no service classes or application services are named anywhere. |
| cqrs | no | – | [3] Module dependency graph (directory → directory, number of file imports); [15] lib/api/client.ts | backend/app/api mixes read paths (search, analysis, streaming ask) and write paths (repo import/job start) in the same modules [3][15]; no separate command or query handlers exist. |
| event_driven | no | – | [10] Role naming conventions (files and type names); [11] README.md; [17] lib/hooks.ts | Work is handed off through a Job model and backend/app/worker.py running in-process [10][11], and the UI polls with useAsync(pollMs) [17]; no event bus, pub/sub or domain events are present. |
| hexagonal | no | – | [2] Directory tree (code files, depth ≤ 3); [4] Layers and layer violations; [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence | Only 1 abstract type exists among 151 types (in backend/app/rag) and the domain layer is a single file [6][4]; there are no ports/adapters or dependency-inversion edges anywhere in the module graph [3]. |
| microservices | no | – | [2] Directory tree (code files, depth ≤ 3); [11] README.md | One backend package and one Next.js app are deployed together; the README states `npm run dev:api` 'runs the job worker in-process' [11] and no per-service manifests or compose services appear in the tree [2]. |
| mvc | no | – | [2] Directory tree (code files, depth ≤ 3); [10] Role naming conventions (files and type names) | The frontend is App Router pages/components (Page/View/Config naming only) and the backend is FastAPI routers plus ORM models, with no controller/view/model separation or framework MVC structure [10]. |
| repository | no | – | [10] Role naming conventions (files and type names); [13] backend/app/models.py; [14] backend/app/core/db.py | The naming scan finds a 'Repository' type but 0 repository files [10]; persistence is reached through SQLAlchemy models in backend/app/models.py and raw session_scope()/get_session() helpers rather than DAO abstractions [13][14]. |

## Design problems

### 1. backend/app is a dependency web: every subpackage imports the root package and each other (high, cycle)

- **Measured:** 1 strongly connected component of 6 modules (backend/app → backend/app/analysis → backend/app); ~20 module edges flagged as cycles, e.g. api→rag (5), rag→app (3), agents→rag (4), analysis→agents (1), ingestion→rag (2)
- **Impact:** No subpackage can be moved, tested or refactored in isolation; a change in analysis forces re-evaluation of api, rag, agents and ingestion simultaneously, and the import order inside backend/app is undefined.
- **Suggested refactoring:** Make backend/app/__init__.py free of re-exports that create back-edges, then enforce a one-way graph: core (leaf) ← {ingestion, rag} ← analysis ← agents ← api. Move the cross-cutting helpers currently imported from the root package into backend/app/core or a new backend/app/shared, and let api import only analysis/rag through thin modules instead of reaching into them.
- **Evidence:** [3] Module dependency graph (directory → directory, number of file imports); [5] Dependency cycles (Tarjan SCC)

### 2. backend/app/core is an undifferentiated shared kernel (zone of pain) (high, coupling)

- **Measured:** core: 6 files, 638 lines, Ca=25, Ce=0, I=0.0, A=0.0, D=1.0; config.py fan-in 23, models.py fan-in 19, db.py fan-in 15
- **Impact:** Any edit to configuration, ORM models or the SQLite engine touches all 25 dependents across api, ingestion, rag, analysis and agents; core is also mislabelled as 'infrastructure' while being imported by presentation and domain alike [4][6].
- **Suggested refactoring:** Split core into backend/app/config (Settings/get_settings only), backend/app/persistence (models.py + db.py) and backend/app/llm (core/llm.py). Keep config.py as the single stable leaf; move models.py out of core so api and analysis no longer depend on ORM definitions.
- **Evidence:** [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence; [12] backend/app/core/config.py; [13] backend/app/models.py; [14] backend/app/core/db.py

### 3. No application layer: presentation imports business logic directly (medium, layering)

- **Measured:** api: Ca=1, Ce=15, I=0.938, D=0.062; api→rag (5), api→analysis (3), api→agents (2), api→ingestion (1); layer assignment covers only 15% of files and defines no application tier
- **Impact:** Use cases live inside HTTP handlers' callees, so business rules cannot be exercised without the transport, and swapping FastAPI for another entry point would require rewriting the same logic wiring.
- **Suggested refactoring:** Introduce backend/app/services with one module per use case (import_repo, ask_rag, ask_agentic, run_analysis) that owns orchestration over ingestion/rag/analysis; reduce backend/app/api to DTO mapping and SSE plumbing.
- **Evidence:** [3] Module dependency graph (directory → directory, number of file imports); [4] Layers and layer violations; [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence

### 4. Long React components concentrate fetch, render and streaming logic (medium, complexity)

- **Measured:** ChatView 244 lines; FindingsPanel 153; ArchitectureView 110 + Overview 110 in one file; RulesPanel 108; DependencyGraph 105; app/repos/[id]/architecture = 8 files/1203 lines with I=1.0, Ca=0
- **Impact:** These components mix data fetching (streamAsk handlers), state and presentation, so they cannot be unit-tested in isolation and any UI change risks breaking the streaming protocol in lib/api/client.ts.
- **Suggested refactoring:** Extract hooks next to lib/hooks.ts — useChatStream(), useArchitecture(), useFindings() — and split ChatView into MessageList, Composer and CitationPanel; split ArchitectureView.tsx so Overview and the graph live in separate files.
- **Evidence:** [7] God classes and long functions; [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence

### 5. backend/evals is a leaf that depends on the whole backend internals (medium, coupling)

- **Measured:** evals: 8 files, 1370 lines, Ca=0, Ce=16, I=1.0; evals→core (10), →ingestion (5), →analysis (3), →rag (3), →agents (2), →app (3)
- **Impact:** Every backend refactor breaks the evaluation harness, and evals cannot run against a deployed system or a different entry point; it also couples metrics to internal module layout.
- **Suggested refactoring:** Give evals a facade: expose backend/app/eval_api.py (or CLI entry points in backend/scripts) that returns retrieval/faithfulness results, and have evals import only that plus core.config.
- **Evidence:** [3] Module dependency graph (directory → directory, number of file imports); [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence

### 6. Monolithic stage functions in the ingestion and analysis pipelines (medium, complexity)

- **Measured:** run_ingestion 113 lines (highest fan-out file, 12); _fact_blocks 150 + _analyze 95 in analysis/interpret.py; report.render 154; parser.parse_source 94
- **Impact:** Stages cannot be tested or replaced independently, and a failure mid-pipeline is hard to attribute because parse/chunk/embed/index/report are interleaved inside single functions.
- **Suggested refactoring:** Split run_ingestion into stage functions (parse → chunk → embed → index) with small typed inputs/outputs; extract _fact_blocks/_analyze into backend/app/analysis/rules.py and report.render into per-section renderers.
- **Evidence:** [7] God classes and long functions; [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence

### 7. Data access is not abstracted behind repositories (low, coupling)

- **Measured:** Naming scan: Repository = 0 files, 1 type; 15 ORM classes in backend/app/models.py (277 lines); db.py exposes session_scope()/get_session() used directly
- **Impact:** Session and SQL concerns leak into analysis, rag and ingestion, so the SQLite/WAL specifics in core/db.py are visible to business modules and swapping stores would touch many call sites.
- **Suggested refactoring:** Add backend/app/repositories/{repository,symbol,chunk,job}_repository.py wrapping session_scope(); keep models.py private to persistence and have services depend only on repository interfaces.
- **Evidence:** [10] Role naming conventions (files and type names); [13] backend/app/models.py; [14] backend/app/core/db.py

### 8. Declared dependencies that no import was found for (low, dependency)

- **Measured:** 7 of 39 declared packages flagged as possibly unused: mermaid, react-dom, uvicorn, langchain, einops, tree-sitter, gitpython; 0 version conflicts, 0 unpinned prod deps
- **Impact:** Either the analysis is blind to dynamic/CLI usage (uvicorn for `npm run dev:api`, tree-sitter for parsers) or these are dead weight that enlarges install surface and audit scope.
- **Suggested refactoring:** Verify each flagged package with a runtime import trace; declare uvicorn explicitly as a dev dependency of the api command, confirm tree-sitter/langchain usage in ingestion/agents, and drop einops if genuinely unused.
- **Evidence:** [9] Dependencies (manifests); [11] README.md

## Diagrams

### System context (C4)

```mermaid
C4Context
title System context: AI Software Architecture Assistant
Person(dev, "Developer / Operator", "Imports repositories, asks architecture questions via chat, reviews answers with citations, runs evaluations, and manag…")
System(sys, "AI Software Architecture Assistant", "An assistant that ingests Git repositories and answers architecture questions with cited sources, using RAG, a ReAct ag…")
System_Ext(llm_local, "Unsloth Studio Local LLM", "OpenAI-compatible local LLM server serving Qwen4-35B-A3B at http://127.0.0.1:8888/v1. Default model provider all calls …")
System_Ext(openrouter, "OpenRouter", "Opt-in remote LLM gateway, only used when OPENROUTER_ENABLED=true. No fallback from local to remote.")
System_Ext(langsmith, "LangSmith", "Observability and tracing platform for LangChain/LangGraph runs.")
Rel(dev, sys, "Uses web UI to import repos and chat")
Rel(sys, llm_local, "LLM completions for RAG and agentic pipelines")
Rel(sys, openrouter, "Optional remote LLM calls only when OPENROUTER_ENABLED=true")
Rel(sys, langsmith, "Tracing and observability for LangChain/LangGraph runs")
```

### Containers (C4)

```mermaid
C4Container
title Containers: AI Software Architecture Assistant
Person(dev, "Developer / Operator", "Imports repositories, asks architecture questions via chat, reviews answers with citations, runs evaluations, and manag…")
System_Boundary(sys_b, "AI Software Architecture Assistant") {
  Container(web, "Next.js Web Frontend", "Next.js 16 App Router , TypeScript, Tailwind 4", "Web UI with pages for repository overview, repo detail architecture view, job progress , and chat. Proxies /api to the …")
  Container(api, "FastAPI Backend Server", "Python 3.12, FastAPI, SQLAlchemy, Alembic", "REST API server on :8000 that runs the job worker in-process. Handles repository ingestion, RAG queries, agentic chat, …")
  ContainerDb(db, "SQLite Knowledge Store", "SQLite WAL mode", "Knowledge store holding embeddings as float32 BLOBs with exact numpy cosine search and FTS5 bm25 keyword search. File a…")
  Container(evals, "Evaluation Suite", "Python pytest", "Test and evaluation harness measuring retrieval precision/recall, faithfulness, latency, tokens, and model comparisons.…")
}
System_Ext(llm_local, "Unsloth Studio Local LLM", "OpenAI-compatible local LLM server serving Qwen4-35B-A3B at http://127.0.0.1:8888/v1. Default model provider all calls …")
System_Ext(openrouter, "OpenRouter", "Opt-in remote LLM gateway, only used when OPENROUTER_ENABLED=true. No fallback from local to remote.")
System_Ext(langsmith, "LangSmith", "Observability and tracing platform for LangChain/LangGraph runs.")
Rel(dev, web, "Uses web UI to import repos and chat", "HTTPS")
Rel(web, api, "Proxies /api requests", "HTTP/JSON")
Rel(api, db, "Reads/writes knowledge store embeddings, FTS5, repo metadat", "SQL")
Rel(api, llm_local, "LLM completions for RAG and agentic pipelines", "OpenAI-compatible HTTP")
Rel(api, openrouter, "Optional remote LLM calls only when OPENROUTER_ENABLED=true", "OpenAI-compatible HTTP")
Rel(api, langsmith, "Tracing and observability for LangChain/LangGraph runs", "HTTPS")
Rel(evals, db, "Runs evaluation queries against knowledge store", "SQL")
Rel(evals, llm_local, "Model comparison and faithfulness evaluation", "OpenAI-compatible HTTP")
```

### Components: Next.js Web Frontend (C4)

```mermaid
C4Component
title Components: Next.js Web Frontend
Container_Boundary(web_b, "Next.js Web Frontend") {
  Component(web__root, "root", "Next.js 16 App Router , TypeScript, Tai…", "3 files, 134 lines")
  Component(web__components, "_components", "Next.js 16 App Router , TypeScript, Tai…", "3 files, 139 lines, presentation layer")
  Component(web_chat, "chat", "Next.js 16 App Router , TypeScript, Tai…", "5 files, 719 lines")
  Component(web_repos, "repos", "Next.js 16 App Router , TypeScript, Tai…", "2 files, 91 lines")
  Component(web_repos__id, "repos/ id", "Next.js 16 App Router , TypeScript, Tai…", "5 files, 404 lines")
  Component(web_repos__id__architecture, "repos/ id /architecture", "Next.js 16 App Router , TypeScript, Tai…", "8 files, 1203 lines")
}
Rel(web__root, web__components, "imports 3")
Rel(web_chat, web__components, "imports 2")
Rel(web_repos, web__components, "imports 1")
Rel(web_repos__id, web__components, "imports 3")
Rel(web_repos__id__architecture, web__components, "imports 3")
Rel(web_repos__id__architecture, web_repos__id, "imports 1")
```

### Components: FastAPI Backend Server (C4)

```mermaid
C4Component
title Components: FastAPI Backend Server
Container_Boundary(api_b, "FastAPI Backend Server") {
  Component(api__root, "root", "Python 3.12, FastAPI, SQLAlchemy, Alemb…", "5 files, 829 lines, presentation layer")
}
```

### Components: Evaluation Suite (C4)

```mermaid
C4Component
title Components: Evaluation Suite
Container_Boundary(evals_b, "Evaluation Suite") {
  Component(evals__root, "root", "Python pytest", "8 files, 1370 lines")
}
```

### Module dependencies (red = cycle)

```mermaid
flowchart LR
  m_backend_app["backend/app"]
  m_backend_app_core["backend/app/core"]
  m_backend_app_api["backend/app/api"]
  m_backend_app_rag["backend/app/rag"]
  m_backend_evals["backend/evals"]
  m_backend_app_ingestion["backend/app/ingestion"]
  m_lib_api["lib/api"]
  m_backend_app_agents["backend/app/agents"]
  m_app__components["app/_components"]
  m_backend_app_analysis["backend/app/analysis"]
  m_lib["lib"]
  m_app_repos__id__architecture["app/repos/ id /architecture"]
  m_app_repos__id["app/repos/ id"]
  m_app["app"]
  m_app_chat["app/chat"]
  m_app_repos["app/repos"]
  m_backend_migrations["backend/migrations"]
  m_backend_migrations_versions["backend/migrations/versions"]
  m_backend_scripts["backend/scripts"]
  m["."]
  m_app -->|3| m_app__components
  m_app__components -->|1| m_lib
  m_app__components -->|1| m_lib_api
  m_app_chat -->|2| m_app__components
  m_app_chat -->|1| m_lib
  m_app_chat -->|3| m_lib_api
  m_app_repos -->|1| m_app__components
  m_app_repos -->|1| m_lib
  m_app_repos -->|1| m_lib_api
  m_app_repos__id -->|3| m_app__components
  m_app_repos__id -->|3| m_lib
  m_app_repos__id -->|4| m_lib_api
  m_app_repos__id__architecture -->|3| m_app__components
  m_app_repos__id__architecture -->|1| m_app_repos__id
  m_app_repos__id__architecture -->|1| m_lib
  m_app_repos__id__architecture -->|7| m_lib_api
  m_backend_app -->|1| m_backend_app_analysis
  m_backend_app -->|4| m_backend_app_api
  m_backend_app -->|6| m_backend_app_core
  m_backend_app -->|1| m_backend_app_ingestion
  m_backend_app_agents -->|2| m_backend_app
  m_backend_app_agents -->|7| m_backend_app_core
  m_backend_app_agents -->|1| m_backend_app_ingestion
  m_backend_app_agents -->|4| m_backend_app_rag
  m_backend_app_analysis -->|2| m_backend_app
  m_backend_app_analysis -->|1| m_backend_app_agents
  m_backend_app_analysis -->|5| m_backend_app_core
  m_backend_app_analysis -->|1| m_backend_app_ingestion
  m_backend_app_analysis -->|1| m_backend_app_rag
  m_backend_app_api -->|6| m_backend_app
  m_backend_app_api -->|2| m_backend_app_agents
  m_backend_app_api -->|3| m_backend_app_analysis
  m_backend_app_api -->|7| m_backend_app_core
  m_backend_app_api -->|1| m_backend_app_ingestion
  m_backend_app_api -->|5| m_backend_app_rag
  m_backend_app_ingestion -->|2| m_backend_app
  m_backend_app_ingestion -->|1| m_backend_app_analysis
  m_backend_app_ingestion -->|4| m_backend_app_core
  m_backend_app_ingestion -->|2| m_backend_app_rag
  m_backend_app_rag -->|3| m_backend_app
  m_backend_app_rag -->|7| m_backend_app_core
  m_backend_app_rag -->|1| m_backend_app_ingestion
  m_backend_evals -->|3| m_backend_app
  m_backend_evals -->|2| m_backend_app_agents
  m_backend_evals -->|3| m_backend_app_analysis
  m_backend_evals -->|10| m_backend_app_core
  m_backend_evals -->|5| m_backend_app_ingestion
  m_backend_evals -->|3| m_backend_app_rag
  m_backend_migrations -->|1| m_backend_app
  m_backend_migrations -->|2| m_backend_app_core
  m_backend_migrations_versions -->|1| m_backend_app
  m_backend_scripts -->|1| m_backend_app
  linkStyle 16,17,19,20,22,23,24,25,27,28,29,30,31,33,34,35,36,38,39,41 stroke:#d33,stroke-width:2px
```

## Static facts

### Dependency cycles

- backend/app → backend/app/analysis → backend/app (6 modules)

File-level import cycles: 0.

### Module metrics

| Module | Files | Ca | Ce | I | A | D | Zone | Layer |
|---|---|---|---|---|---|---|---|---|
| backend/app | 4 | 19 | 9 | 0.321 | 0.0 | 0.679 | – | domain |
| backend/app/core | 6 | 25 | 0 | 0.0 | 0.0 | 1.0 | pain | infrastructure |
| backend/app/api | 5 | 1 | 15 | 0.938 | 0.0 | 0.062 | – | presentation |
| backend/app/rag | 6 | 10 | 6 | 0.375 | 0.083 | 0.542 | – | – |
| backend/evals | 8 | 0 | 16 | 1.0 | 0.0 | 0.0 | – | – |
| backend/app/ingestion | 7 | 8 | 7 | 0.467 | 0.0 | 0.533 | – | – |
| lib/api | 2 | 15 | 0 | 0.0 | 0.0 | 1.0 | pain | presentation |
| backend/app/agents | 5 | 3 | 11 | 0.786 | 0.0 | 0.214 | – | – |
| app/_components | 3 | 11 | 2 | 0.154 | 0.0 | 0.846 | pain | presentation |
| backend/app/analysis | 10 | 4 | 8 | 0.667 | 0.0 | 0.333 | – | – |
| lib | 1 | 7 | 0 | 0.0 | 0.0 | 1.0 | pain | – |
| app/repos/[id]/architecture | 8 | 0 | 5 | 1.0 | 0.0 | 0.0 | – | – |
| app/repos/[id] | 5 | 1 | 3 | 0.75 | 0.0 | 0.25 | – | – |
| app | 3 | 0 | 3 | 1.0 | 0.0 | 0.0 | – | – |
| app/chat | 5 | 0 | 3 | 1.0 | 0.0 | 0.0 | – | – |
| app/repos | 2 | 0 | 3 | 1.0 | 0.0 | 0.0 | – | – |
| backend/migrations | 1 | 0 | 3 | 1.0 | 0.0 | 0.0 | – | infrastructure |
| backend/migrations/versions | 2 | 0 | 1 | 1.0 | 0.0 | 0.0 | – | infrastructure |
| backend/scripts | 1 | 0 | 1 | 1.0 | 0.0 | 0.0 | – | – |
| . | 2 | 0 | 0 | – | 0.0 | – | – | – |

### Layers

Coverage 15% of code files; 0 violation(s).

_None._

### God classes

_None._

### Long functions

| Function | File | Lines |
|---|---|---|
| ChatView | app/chat/ChatView.tsx | 244 |
| upgrade | backend/migrations/versions/0001_initial.py | 200 |
| render | backend/app/analysis/report.py | 154 |
| FindingsPanel | app/repos/[id]/architecture/Findings.tsx | 153 |
| _fact_blocks | backend/app/analysis/interpret.py | 150 |
| run | backend/evals/run_answers.py | 149 |
| run_ingestion | backend/app/ingestion/pipeline.py | 113 |
| ArchitectureView | app/repos/[id]/architecture/ArchitectureView.tsx | 110 |
| Overview | app/repos/[id]/architecture/ArchitectureView.tsx | 110 |
| RulesPanel | app/repos/[id]/architecture/RulesPanel.tsx | 108 |

_… and 5 more._

### Hotspots (churn × complexity)

_Not available: git log failed: fatal: your current branch 'main' does not have any commits yet._

### Dependencies

39 declared packages.

- **Possibly unused:** mermaid, react-dom, uvicorn, langchain, einops, tree-sitter, gitpython

### Drift since the previous snapshot

- New module cycles: 0; resolved: 0
- Layer violations: +0

---
_Generated with 2 LLM call(s), 18552 tokens, in 151 s. Patterns and problems are the model's interpretation of the facts above; check the cited evidence._
