"""Markdown export of an architecture analysis (facts + LLM interpretation + Mermaid diagrams).

GitHub and most Markdown viewers render the ```mermaid blocks. For PDF, the web page has a print
stylesheet (browser "Save as PDF").
"""

from __future__ import annotations

from typing import Any


def _ev_label(report: dict[str, Any], ids: list[int]) -> str:
    ev = {e["chunk_id"]: e for e in report.get("evidence", [])}
    out = []
    for i in ids:
        e = ev.get(i)
        if e:
            out.append(f"[{i}] {e['header'] if e['path'].startswith('(') else e['path']}")
    return "; ".join(out)


def _table(rows: list[dict[str, Any]], cols: list[tuple[str, str]], limit: int = 25) -> list[str]:
    if not rows:
        return ["_None._", ""]
    out = ["| " + " | ".join(h for _, h in cols) + " |", "|" + "---|" * len(cols)]
    for r in rows[:limit]:
        out.append(
            "| "
            + " | ".join("–" if r.get(k) is None else str(r.get(k)).replace("|", "\\|") for k, _ in cols)
            + " |"
        )
    if len(rows) > limit:
        out.append(f"\n_… and {len(rows) - limit} more._")
    return [*out, ""]


def render(
    repo_name: str,
    facts: dict[str, Any],
    report: dict[str, Any] | None,
    metrics: dict[str, Any] | None = None,
) -> str:
    s = facts["summary"]
    md = [f"# Architecture report: {repo_name}", ""]
    md.append(
        f"Commit `{(facts.get('commit_sha') or 'working tree')[:12]}` · {s['code_files']} code files, "
        f"{s['lines']} lines, {s['modules']} modules · languages: "
        + ", ".join(f"{k} {v}" for k, v in s["languages"].items())
    )
    md.append("")
    if report:
        md += ["## Summary", "", report.get("summary") or "_No summary._", ""]
        md += [
            "## Architectural patterns",
            "",
            "| Pattern | Present | Confidence | Evidence | Rationale |",
            "|---|---|---|---|---|",
        ]
        for p in report["patterns"]:
            md.append(
                f"| {p['name']} | {'yes' if p['present'] else 'no'} | {p['confidence'] or '–'} | "
                f"{_ev_label(report, p['evidence']) or '–'} | "
                f"{(p['rationale'] or p.get('note') or '').replace('|', '/')} |"
            )
        md += ["", "## Design problems", ""]
        for i, p in enumerate(report["problems"], 1):
            md += [f"### {i}. {p['title']} ({p['severity']}, {p['category']})", ""]
            if p.get("metrics"):
                md.append(f"- **Measured:** {p['metrics']}")
            if p.get("impact"):
                md.append(f"- **Impact:** {p['impact']}")
            if p.get("refactoring"):
                md.append(f"- **Suggested refactoring:** {p['refactoring']}")
            md.append(
                f"- **Evidence:** {_ev_label(report, p['evidence'])}"
                + (" · _found by static analysis_" if p.get("origin") == "static" else "")
            )
            md.append("")
        d = report.get("diagrams") or {}
        md += ["## Diagrams", ""]
        for key, title in (("context", "System context (C4)"), ("container", "Containers (C4)")):
            if d.get(key):
                md += [f"### {title}", "", "```mermaid", d[key], "```", ""]
        for comp in d.get("components", []):
            md += [f"### Components: {comp['container']} (C4)", "", "```mermaid", comp["code"], "```", ""]
        if d.get("modules"):
            md += ["### Module dependencies (red = cycle)", "", "```mermaid", d["modules"], "```", ""]
    else:
        md += ["_No LLM interpretation yet: this report contains the static facts only._", ""]

    md += ["## Static facts", "", "### Dependency cycles", ""]
    cyc = facts["cycles"]["modules"]
    md += [f"- {' → '.join(c['example'])} ({len(c['members'])} modules)" for c in cyc] or [
        "_No module cycles._"
    ]
    md += ["", f"File-level import cycles: {facts['cycles']['file_cycle_count']}.", ""]
    md += ["### Module metrics", ""]
    md += _table(
        facts["modules"],
        [
            ("module", "Module"),
            ("files", "Files"),
            ("ca", "Ca"),
            ("ce", "Ce"),
            ("instability", "I"),
            ("abstractness", "A"),
            ("distance", "D"),
            ("zone", "Zone"),
            ("layer", "Layer"),
        ],
        30,
    )
    lay = facts["layers"]
    md += [
        "### Layers",
        "",
        f"Coverage {lay['coverage']:.0%} of code files; {lay['violation_count']} violation(s).",
        "",
    ]
    md += _table(
        lay["violations"],
        [("src", "From"), ("src_layer", "Layer"), ("dst", "To"), ("dst_layer", "Layer")],
        15,
    )
    md += ["### God classes", ""]
    md += _table(
        facts["god_classes"],
        [
            ("name", "Class"),
            ("path", "File"),
            ("methods", "Methods"),
            ("lines", "Lines"),
            ("coupling", "Coupling"),
        ],
        15,
    )
    md += ["### Long functions", ""]
    md += _table(facts["long_functions"], [("name", "Function"), ("path", "File"), ("lines", "Lines")], 10)
    hot = facts["hotspots"]
    md += ["### Hotspots (churn × complexity)", ""]
    if hot.get("available"):
        md += _table(
            hot["items"],
            [("path", "File"), ("commits", "Commits"), ("complexity", "Complexity"), ("score", "Score")],
            10,
        )
    else:
        md += [f"_Not available: {hot.get('reason')}._", ""]
    dep = facts["dependencies"]
    md += ["### Dependencies", "", f"{dep['total']} declared packages.", ""]
    for key, title in (
        ("conflicts", "Version conflicts"),
        ("duplicates", "Declared in several scopes"),
        ("unpinned", "Unpinned"),
        ("possibly_unused", "Possibly unused"),
    ):
        if dep.get(key):
            md.append(f"- **{title}:** " + ", ".join(x["name"] for x in dep[key][:20]))
    if dep.get("outdated"):
        md.append(
            "- **Outdated majors:** "
            + ", ".join(f"{x['name']} {x['declared']} → {x['latest']}" for x in dep["outdated"][:20])
        )
    md.append("")
    if facts.get("rules"):
        md += ["### Fitness rules", ""]
        md += [
            f"- {'✅' if r['passed'] else '❌'} `{r['rule']}` — {r['violation_count']} violation(s)"
            for r in facts["rules"]
        ]
        md.append("")
    if facts.get("drift"):
        dr = facts["drift"]
        md += [
            "### Drift since the previous snapshot",
            "",
            f"- New module cycles: {len(dr['new_module_cycles'])}; "
            f"resolved: {len(dr['resolved_module_cycles'])}",
            f"- Layer violations: {dr['layer_violations_delta']:+d}",
            "",
        ]
    if metrics:
        md += [
            "---",
            f"_Generated with {metrics.get('llm_calls', 0)} LLM call(s), "
            f"{metrics.get('prompt_tokens', 0) + metrics.get('completion_tokens', 0)} tokens, "
            f"in {metrics.get('elapsed_ms', 0) / 1000:.0f} s. Patterns and problems are the model's "
            f"interpretation of the facts above; check the cited evidence._",
        ]
    return "\n".join(md) + "\n"
