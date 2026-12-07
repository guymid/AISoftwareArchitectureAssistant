# AI Software Architecture Assistant

An assistant that ingests Git repositories and answers architecture questions with cited sources.
It uses RAG, a ReAct agent, static analysis and multi-agent review. Evaluation is part of the
system: retrieval precision and recall, faithfulness, latency, tokens, and model comparisons.

See [docs/PLAN.md](docs/PLAN.md) for the full plan and stage status.

## Stack

| Layer | Technology |
|---|---|
| Frontend | Next.js 16 (App Router, Cache Components), TypeScript, Tailwind 4 |
| Backend | Python 3.12, FastAPI, SQLAlchemy, Alembic (`backend/`) |
| AI orchestration | LangChain 1.x, LangGraph 1.x |
| LLM | Local **Unsloth Studio** (OpenAI-compatible, Qwen4-35B-A3B). OpenRouter is opt-in |
| Embeddings | Sentence Transformers, in-process (`bge-small-en-v1.5`) |
| Knowledge store | SQLite (WAL) — embeddings as float32 BLOBs with exact numpy cosine search, FTS5 (bm25) keyword search |
| Code analysis | Tree-sitter (Python, TS/JS, Java, Go, C#, Rust) |
| Observability | LangSmith |

## Local-first LLM policy

* With no explicit choice, every model call goes to `LOCAL_LLM_BASE_URL`.
* OpenRouter can only be used when `OPENROUTER_ENABLED=true`. Otherwise the gateway raises
  `RemoteLLMDisabledError`. Nothing falls back from local to remote.
* Tests force local-only mode. LLM tests are skipped, not redirected, when the local server is down.

## Getting started

Prerequisites: Node 20+, [uv](https://docs.astral.sh/uv/), and Unsloth Studio
serving a model at `http://127.0.0.1:8888/v1`.

```bash
cp .env.example .env.local        # then fill in keys
npm install
cd backend && uv sync && cd ..

npm run db:migrate                # creates/updates the SQLite file .data/arch.db
npm run dev:api                   # FastAPI on :8010 (runs the job worker in-process)
npm run dev                       # Next.js on :3000 (proxies /api -> :8010)
```

Open http://localhost:3000. The overview page shows the health of every component. Import a
repository by HTTPS URL or local path under **Repositories**, then ask questions under **Chat**:
answers stream in with numbered citations that open the cited source, and the assistant says so
when the indexed code doesn't contain the answer.

Chat has two pipelines:

* **RAG** retrieves once and answers in one LLM call (a few seconds).
* **Agentic** plans the question, investigates with tools, writes the answer from the evidence it
  collected, and has a reviewer check every claim against that evidence. It is slower (tens of
  seconds), and you can watch each step as it happens. Tools: `search_code`, `grep`,
  `read_file`, `list_directory`, `inspect_symbol`, `find_references`, `follow_dependencies`,
  `get_docs`, `git_history` and read-only `sql_query`. They read the index, not the checkout on
  disk, so a path can't reach outside the repository; SQL runs on a read-only connection and can
  only see one snapshot.

Add a `.archignore` file (gitignore syntax) to a repository to keep paths out of the index.

**Architecture** (button on a repository page) has two layers:

* **Static facts**, computed on every (re-)index with no LLM:
  * the module dependency graph and its cycles (Tarjan SCC)
  * Martin's instability, abstractness and distance metrics, with a main-sequence chart
  * layers inferred from folder and file names, and layer violations
  * god classes and long functions
  * hotspots (git churn × complexity)
  * dependency hygiene: version conflicts, unpinned and possibly unused packages; the outdated check is opt-in (`ANALYSIS_CHECK_REGISTRY=true`)
  * your **fitness rules**, e.g. `src/ui/** must not import src/db/**`, `domain/** may only import domain/**`, `backend/** must not depend on requests`
  * drift since the previous snapshot

  The interactive dependency graph highlights cycles.
* **AI analysis** (one click, about a minute or two on the local model): the model reads the facts as numbered evidence. It then:
  * assesses ten architectural patterns, each with a confidence level and citations
  * explains design problems against the metrics, with suggested refactorings
  * proposes a C4 model

  The backend validates the C4 structure and generates the Mermaid code itself (context, container and component views). Any measured issue the model leaves out is added from the static facts. Reports export to Markdown, or print to PDF.

**Requirements** (button on a repository page) turns a business requirement or user story into an
implementation plan for that codebase. Paste the text, or give a GitHub issue URL
(`https://github.com/OWNER/REPO/issues/N`; set `GITHUB_TOKEN` for private repositories or a
higher rate limit). It takes a few minutes on the local model. The `requirements` graph runs five
steps:

1. **clarify**: assumptions, open questions with the default the plan assumes, out of scope
2. **decompose**: functional and non-functional requirements with acceptance criteria
3. **map to code**: the agent searches the index with the same read-only tools as the chat agent
   and lists the files and symbols that must change
4. **plan**: tasks with file-level changes, new components, data and API changes, test strategy,
   risks, estimates and dependencies
5. **review**, with no LLM: every existing file and symbol the plan names is checked against the
   index, every requirement must be covered, and task dependencies must not form a cycle. Errors go
   back to the planner once; whatever still fails stays visible, flagged as not found.

The plan is a checklist you can tick off. It exports to Markdown, or to one GitHub issue per task
as JSON. Nothing is posted to GitHub: create the issues yourself, for example with
`gh issue create`.

**Review** (button on a repository page, or "Review this plan" on a plan) runs three reviewers in
parallel over the whole indexed snapshot, a requirements plan, or a git diff (`base`…`head` in the
indexed checkout; head `WORKTREE` reviews uncommitted changes). The `multi_review` graph:

1. **prepare**, with no LLM: static candidates for each reviewer. Security candidates come from
   line-based scanners: hard-coded secrets (always masked), SQL built from strings, shell and `eval`
   calls, unsafe deserialization, disabled TLS checks, weak hashes and debug flags. With
   `REVIEW_OSV_LOOKUP=true`, they also include known CVEs in exactly pinned dependencies (this sends
   package names and versions to osv.dev). Architecture candidates are cycles, layer violations,
   failing fitness rules and god classes. Feasibility candidates cover tests, hotspots and the
   shape of the plan or diff. For a diff, only the added lines are scanned. Repository code is
   never executed.
2. **supervisor** fans out with LangGraph `Send` to the **architecture**, **security** and
   **feasibility** reviewers. Each one verifies its candidates with the read-only index tools,
   looks for what the static checks miss (for example a route without the auth dependency its
   neighbours have), and returns typed findings that cite evidence. It also dismisses the
   candidates it judges to be false positives, with a reason.
3. **synthesize**: duplicates across reviewers are merged and the highest severity wins. A
   severity disagreement of two or more levels is flagged. A high-precision static candidate that
   no reviewer confirmed or dismissed is kept as a `static` finding. Findings are ranked by
   severity × confidence plus agreement, and the verdict follows from the severities.

Accept or reject each finding, with an optional note. The Markdown export leaves rejected findings
out.

## Evaluation

```bash
cd backend
uv run python -m evals.run_retrieval   # vector vs keyword vs hybrid vs hybrid+rerank (no LLM; vector is the default)
uv run python -m evals.run_answers --judge                    # rag_baseline answers, local LLM
uv run python -m evals.run_answers --pipeline agentic --judge # agentic_rag on the same questions
uv run python -m evals.compare         # RAG vs. Agentic RAG table, by question category
uv run python -m evals.run_arch        # architecture reports on 3 reference repos vs. a checklist
uv run python -m evals.run_requirements  # 10 requirements → plans, scored against expected files
uv run python -m evals.run_review --runs 3  # seeded-defect review benchmark (detection, decoy false positives)
uv run python -m evals.run_models      # local model comparison (needs the models served; see below)
uv run python -m evals.calibrate_judge build|judge|report  # judge calibration against human labels
uv run python -m evals.publish         # regenerate the summary, gate, models and judge sections
```

`--judge` adds faithfulness scored by the local model. Use it to compare runs, not as an absolute
score, until the judge is calibrated: `calibrate_judge build` creates 40 answers (8 deliberately
made wrong), a person labels them in the app (**Evaluation → Label answers**, blind to the judge's
scores), and `calibrate_judge report` publishes agreement and Cohen's κ.

The **Evaluation** page in the app shows every stored run, trends over runs, the CI gate baseline,
the model comparison and the calibration status.

**Model comparison:** Unsloth Studio serves only its loaded model unless *Switch model by request*
is on (Settings > API). Turn it on, then pass the models:
`uv run python -m evals.run_models --models local:unsloth/Qwen4-35B-A3B-GGUF,local:unsloth/Inkling-2-Mini-GGUF`.

Both use their own database (`.data/eval.db`), index this repository, score it against the golden
dataset in `backend/evals/datasets/`, save per-question results to `backend/evals/results/`, and
update [docs/RESULTS.md](docs/RESULTS.md). Remote models need `--allow-remote` *and*
`OPENROUTER_ENABLED=true`.

## CI regression gate

```bash
cd backend
uv run python -m evals.run_gate                    # offline replay (what CI runs); exit 1 on a regression
uv run python -m evals.run_gate --record           # after a prompt/retrieval change: re-record (local LLM)
uv run python -m evals.run_gate --update-baseline  # after a scoring-only change: rescore offline
```

CI (`.github/workflows/ci.yml`) runs lint, mypy, the tests that need no LLM, the replayed gate and
the frontend build. Commit `backend/evals/gate/` together with the change that re-recorded it.

## Tests

```bash
npm run test:api:unit             # parser, chunker, graph, RAG, metrics, gateway guard (no services)
cd backend && uv run pytest -m llm            # live tests against the local LLM
cd backend && uv run pytest tests/integration # full pipeline + API (temporary SQLite file)
npm run lint && npm run typecheck
```

## Regenerating the frontend API types

```bash
npm run gen:api                   # FastAPI OpenAPI -> lib/api/schema.d.ts
```
