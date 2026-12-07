"""Exports of a requirements plan: a Markdown document, and one GitHub issue per task.

The issue export is a JSON list of `{title, body, labels}`. Nothing is posted: creating issues is
left to the user (for example with `gh issue create --title … --body-file …`).
"""

from __future__ import annotations

from typing import Any

MARK = {True: "x", False: " "}


def _ref(c: dict[str, Any]) -> str:
    flag = "" if c.get("verified") else " ⚠ not found in the repository"
    syms = c.get("symbols") or []
    missing = set(c.get("missing_symbols") or [])
    parts = [f"`{s}`" + (" ⚠" if s in missing else "") for s in syms]
    parts += [f"+`{s}`" for s in c.get("new_symbols") or []]
    sym = ", ".join(parts)
    return (
        f"**{c.get('action', 'modify')}** `{c['path']}`{flag}"
        + (f" ({sym})" if sym else "")
        + (f": {c['summary']}" if c.get("summary") else "")
    )


def _task_lines(t: dict[str, Any], done: bool) -> list[str]:
    reqs = ", ".join(t.get("requirement_ids") or []) or "none"
    deps = ", ".join(t.get("depends_on") or []) or "none"
    out = [
        f"- [{MARK[done]}] **{t['id']} · {t['title']}** ({t.get('kind', 'code')}, "
        f"{t.get('estimate_hours', 0):g} h, risk {t.get('risk', 'low')})",
        f"  - Implements: {reqs}. Depends on: {deps}.",
    ]
    if t.get("description"):
        out.append(f"  - {t['description']}")
    out += [f"  - {_ref(c)}" for c in t.get("changes") or []]
    return out


def markdown(
    title: str, repo_name: str, out: dict[str, Any], metrics: dict[str, Any] | None, done: list[str]
) -> str:
    c = out.get("clarification", {})
    plan = out.get("plan", {})
    review = out.get("review", {})
    stats = review.get("stats", {})
    tasks = {t["id"]: t for t in plan.get("tasks", [])}
    lines = [
        f"# {title}",
        "",
        f"Repository: **{repo_name}** · commit `{(out.get('commit_sha') or 'n/a')[:10]}` · "
        f"prompt `{out.get('prompt_version')}`",
        "",
    ]
    src = out.get("input", {})
    if src.get("source_url"):
        lines += [f"Source: {src['source_url']}", ""]
    lines += ["## Requirement", "", "> " + (src.get("text") or "").replace("\n", "\n> "), ""]
    if c.get("summary"):
        lines += [c["summary"], ""]
    if c.get("assumptions"):
        lines += ["### Assumptions", "", *[f"- {a}" for a in c["assumptions"]], ""]
    if c.get("open_questions"):
        lines += ["### Open questions", ""]
        lines += [
            f"- {q['question']}"
            + (f" *Why:* {q['why']}" if q.get("why") else "")
            + (f" *Assumed:* {q['default_assumption']}" if q.get("default_assumption") else "")
            for q in c["open_questions"]
        ]
        lines.append("")
    if c.get("out_of_scope"):
        lines += ["### Out of scope", "", *[f"- {o}" for o in c["out_of_scope"]], ""]

    lines += [
        "## Requirements",
        "",
        "| Id | Kind | Priority | Requirement | Acceptance criteria |",
        "|---|---|---|---|---|",
    ]
    for r in out.get("requirements", []):
        acc = "<br>".join(r.get("acceptance_criteria") or [])
        lines.append(
            f"| {r['id']} | {r['kind'].replace('_', '-')} | {r['priority']} | "
            f"{_cell(r['text'])} | {_cell(acc)} |"
        )
    lines.append("")

    lines += ["## Affected code", ""]
    for a in out.get("affected", []):
        syms = ", ".join(f"`{s}`" for s in a.get("symbols") or [])
        lines.append(
            f"- `{a['path']}` ({a['change']})"
            + (f" {syms}" if syms else "")
            + (f": {a['reason']}" if a.get("reason") else "")
        )
    if not out.get("affected"):
        lines.append("- none found")
    lines.append("")

    lines += ["## Plan", ""]
    if plan.get("approach"):
        lines += [plan["approach"], ""]
    lines += [
        f"Total estimate: **{plan.get('total_hours', 0):g} h** "
        f"(confidence {plan.get('effort_confidence', 'medium')}).",
        "",
    ]
    lines += ["### Tasks (in execution order)", ""]
    for tid in plan.get("sequence") or list(tasks):
        if tid in tasks:
            lines += _task_lines(tasks[tid], tid in done)
    lines.append("")
    for key, heading in [
        ("data_changes", "Data and schema changes"),
        ("api_changes", "API changes"),
        ("test_strategy", "Test strategy"),
    ]:
        if plan.get(key):
            lines += [f"### {heading}", "", *[f"- {x}" for x in plan[key]], ""]
    if plan.get("new_components"):
        lines += ["### New components", ""]
        lines += [
            f"- **{n['name']}**"
            + (f" `{n['path']}`" if n.get("path") else "")
            + (f": {n['purpose']}" if n.get("purpose") else "")
            for n in plan["new_components"]
        ]
        lines.append("")
    if plan.get("risks"):
        lines += ["### Risks", "", "| Risk | Likelihood | Impact | Mitigation |", "|---|---|---|---|"]
        lines += [
            f"| {_cell(r['risk'])} | {r['likelihood']} | {r['impact']} | {_cell(r.get('mitigation', ''))} |"
            for r in plan["risks"]
        ]
        lines.append("")

    lines += ["## Review", ""]
    lines.append(
        f"{'Passed' if review.get('passed') else 'Not passed'} after {review.get('rounds', 0)} round(s): "
        f"{stats.get('requirements_covered')}/{stats.get('requirements')} requirements covered, "
        f"{stats.get('files_verified')}/{stats.get('files_referenced')} referenced files and "
        f"{stats.get('symbols_verified')}/{stats.get('symbols_referenced')} referenced symbols exist."
    )
    lines.append("")
    for i in review.get("issues", []):
        lines.append(f"- {i['severity']}: {i['message']}")
    if metrics:
        tokens = metrics.get("prompt_tokens", 0) + metrics.get("completion_tokens", 0)
        lines += [
            "",
            f"*Generated in {metrics.get('elapsed_ms', 0) / 1000:.0f} s, {tokens:,} tokens, "
            f"{metrics.get('llm_calls', 0)} LLM calls.*",
        ]
    return "\n".join(lines).rstrip() + "\n"


def _cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def github_issues(title: str, out: dict[str, Any]) -> list[dict[str, Any]]:
    """One issue per task, in execution order, with the requirements it implements."""
    plan = out.get("plan", {})
    tasks = {t["id"]: t for t in plan.get("tasks", [])}
    reqs = {r["id"]: r for r in out.get("requirements", [])}
    issues = []
    for tid in plan.get("sequence") or list(tasks):
        t = tasks.get(tid)
        if t is None:
            continue
        body = [f"Part of: **{title}**", ""]
        if t.get("description"):
            body += [t["description"], ""]
        if t.get("changes"):
            body += ["### Changes", "", *[f"- {_ref(c)}" for c in t["changes"]], ""]
        implemented = [reqs[r] for r in t.get("requirement_ids") or [] if r in reqs]
        if implemented:
            body += ["### Implements", ""]
            for r in implemented:
                body.append(f"- **{r['id']}** {r['text']}")
                body += [f"  - [ ] {a}" for a in r.get("acceptance_criteria") or []]
            body.append("")
        if t.get("depends_on"):
            body += [f"Depends on: {', '.join(t['depends_on'])} (see the issues with those ids).", ""]
        body.append(f"Estimate: {t.get('estimate_hours', 0):g} h · risk {t.get('risk', 'low')}")
        issues.append(
            {
                "task_id": t["id"],
                "title": f"[{t['id']}] {t['title']}",
                "body": "\n".join(body),
                "labels": ["arch-assistant", f"kind:{t.get('kind', 'code')}", f"risk:{t.get('risk', 'low')}"],
            }
        )
    return issues
