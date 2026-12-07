"""What a review looks at, and the deterministic candidates each reviewer starts from.

Three targets:

* **snapshot**: the whole indexed repository.
* **plan**: a Stage 5 requirements plan, reviewed against the code it would change.
* **diff**: the changes between two git refs of the repository's checkout (or a ref and the
  working tree). Refs are resolved to commit SHAs with `git rev-parse --verify` before use, and
  every git call goes through the hardened `gitsafe.run_git`. Only added lines are scanned.

The index the reviewers' tools search is the repository's current snapshot; for a diff target
that is the closest available view of the head.

Candidates are facts and scanner hits rendered as evidence. Reviewers confirm or dismiss them;
`backfill` marks the high-precision ones the synthesizer keeps when a reviewer ignores them.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis import facts as facts_mod
from app.core.config import get_settings
from app.core.gitsafe import GitError, run_git
from app.ingestion.source import checkout_path
from app.models import File, Package, RequirementPlan
from app.review import scanners

ROLES = ("architecture", "security", "feasibility")
WORKTREE = "WORKTREE"
_REF = re.compile(r"^(?!-)(?!.*\.\.)[A-Za-z0-9._/@{}~^+-]{1,200}$")
MAX_DIFF_CHARS = 400_000
BACKFILL_RULES = {
    "hardcoded-secret",
    "aws-access-key",
    "github-token",
    "slack-token",
    "private-key",
    "url-credentials",
    "sql-fstring",
    "sql-format",
    "sql-concat",
    "sql-template",
    "shell-true",
    "os-system",
    "child-process-exec",
    "pickle",
    "eval",
    "module-cycle",
    "layer-violation",
    "rule-failed",
}


class TargetError(ValueError):
    pass


@dataclass
class Candidate:
    key: str  # stable id: rule:path:line
    role: str
    rule: str
    category: str
    severity: str
    title: str
    path: str | None
    line: int | None
    content: str
    backfill: bool = False

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass
class DiffFile:
    path: str
    status: str  # added | modified | deleted | renamed
    added: dict[int, str] = field(default_factory=dict)  # new line number -> text
    removed: int = 0
    text: str = ""

    @property
    def first_line(self) -> int | None:
        return min(self.added) if self.added else None


@dataclass
class Target:
    kind: str  # snapshot | plan | diff
    title: str
    description: str
    scope: set[str] | None  # existing files in focus; None = the whole repository
    facts: dict[str, Any]
    candidates: list[Candidate]
    plan: dict[str, Any] | None = None
    diff: list[DiffFile] = field(default_factory=list)
    spec: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def for_role(self, role: str) -> list[Candidate]:
        return [c for c in self.candidates if c.role == role]


# ------------------------------------------------------------------------------------- diffs


def validate_ref(ref: str) -> str:
    ref = ref.strip()
    if ref == WORKTREE:
        return ref
    if not _REF.match(ref):
        raise TargetError(f"invalid git ref: {ref!r}")
    return ref


def resolve_ref(repo: Path, ref: str) -> str:
    try:
        sha = run_git(
            repo, ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}"]
        ).strip()
    except GitError as e:
        raise TargetError(f"unknown git ref {ref!r}") from e
    if not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        raise TargetError(f"unknown git ref {ref!r}")
    return sha


def parse_diff(text: str) -> list[DiffFile]:
    files: list[DiffFile] = []
    cur: DiffFile | None = None
    new_line = 0
    for raw in text.splitlines():
        if raw.startswith("diff --git "):
            m = re.match(r"diff --git a/(.+?) b/(.+)$", raw)
            cur = DiffFile(path=m.group(2) if m else raw[11:], status="modified")
            files.append(cur)
            cur.text = raw + "\n"
            continue
        if cur is None:
            continue
        cur.text += raw + "\n"
        if raw.startswith("new file mode"):
            cur.status = "added"
        elif raw.startswith("deleted file mode"):
            cur.status = "deleted"
        elif raw.startswith("rename from "):
            cur.status = "renamed"
        elif raw.startswith("@@"):
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", raw)
            new_line = int(m.group(1)) if m else 0
        elif raw.startswith("+++") or raw.startswith("---"):
            continue
        elif raw.startswith("+"):
            cur.added[new_line] = raw[1:]
            new_line += 1
        elif raw.startswith("-"):
            cur.removed += 1
        elif raw.startswith(" "):
            new_line += 1
    return files


def git_diff(repo: Path, base: str, head: str) -> tuple[str, str, str]:
    """(diff text, base sha, head sha or WORKTREE)."""
    base_sha = resolve_ref(repo, validate_ref(base))
    opts = ["diff", "--no-color", "--no-ext-diff", "--no-textconv", "--unified=3", "--find-renames"]
    if validate_ref(head) == WORKTREE:
        text = run_git(repo, [*opts, base_sha, "--"], timeout=60)
        head_sha = WORKTREE
    else:
        head_sha = resolve_ref(repo, head)
        text = run_git(repo, [*opts, f"{base_sha}...{head_sha}", "--"], timeout=60)
    return text[:MAX_DIFF_CHARS], base_sha, head_sha


# -------------------------------------------------------------------------------- candidates


def _import_line(content: str, dst: str) -> int | None:
    """Line of the import in `content` that targets `dst` (best effort, by module stem)."""
    stem = posixpath.splitext(posixpath.basename(dst))[0]
    if stem in ("__init__", "index"):
        stem = posixpath.basename(posixpath.dirname(dst))
    imports = re.compile(r"\b(import|from|require|using|include)\b")
    target = re.compile(rf"\b{re.escape(stem)}\b")
    for n, line in enumerate(content.splitlines(), start=1):
        if imports.search(line) and target.search(line):
            return n
    return None


def _in_scope(paths: list[str | None], scope: set[str] | None) -> bool:
    if scope is None:
        return True
    dirs = {posixpath.dirname(p) for p in scope}
    return any(p and (p in scope or p in dirs or any(s.startswith(p + "/") for s in scope)) for p in paths)


def architecture_candidates(
    f: dict[str, Any], contents: dict[str, str], scope: set[str] | None
) -> list[Candidate]:
    out: list[Candidate] = []
    for c in (f.get("cycles") or {}).get("modules", [])[:10]:
        if not _in_scope(c["members"], scope):
            continue
        ex = " → ".join(c["example"])
        out.append(
            Candidate(
                f"module-cycle:{c['example'][0]}",
                "architecture",
                "module-cycle",
                "cycle",
                "high" if len(c["members"]) > 2 else "medium",
                f"Dependency cycle between {len(c['members'])} modules",
                c["example"][0],
                None,
                f"Modules in the cycle: {', '.join(c['members'])}\nExample path: {ex}",
                backfill=True,
            )  # fmt: skip
        )
    for c in (f.get("cycles") or {}).get("files", [])[:10]:
        if not _in_scope(c["members"], scope):
            continue
        out.append(
            Candidate(
                f"file-cycle:{c['example'][0]}",
                "architecture",
                "file-cycle",
                "cycle",
                "medium",
                f"Import cycle between {len(c['members'])} files",
                c["example"][0],
                None,
                "Import cycle: " + " → ".join(c["example"]),
            )  # fmt: skip
        )
    for v in (f.get("layers") or {}).get("violations", [])[:20]:
        if not _in_scope([v["src"], v["dst"]], scope):
            continue
        line = _import_line(contents.get(v["src"], ""), v["dst"])
        out.append(
            Candidate(
                f"layer-violation:{v['src']}:{v['dst']}",
                "architecture",
                "layer-violation",
                "layering",
                "medium",
                f"{v.get('src_layer')} code imports {v.get('dst_layer')} code",
                v["src"],
                line,
                f"`{v['src']}` ({v.get('src_layer')}) imports `{v['dst']}` ({v.get('dst_layer')}). "
                "The allowed direction is presentation → application → infrastructure → domain.",
                backfill=True,
            )  # fmt: skip
        )
    for r in f.get("rules") or []:
        if r.get("passed") or r.get("kind") == "invalid":
            continue
        first = (r.get("violations") or [{}])[0]
        out.append(
            Candidate(
                f"rule-failed:{r['rule']}",
                "architecture",
                "rule-failed",
                "rule",
                "medium",
                f"Fitness rule fails: {r['rule']}",
                first.get("src"),
                None,
                f"Rule `{r['rule']}` has {r.get('violation_count')} violations, e.g. "
                + "; ".join(f"{v['src']} → {v['dst']}" for v in (r.get("violations") or [])[:5]),
                backfill=True,
            )  # fmt: skip
        )
    for g in f.get("god_classes") or []:
        if not _in_scope([g["path"]], scope):
            continue
        out.append(
            Candidate(
                f"god-class:{g['path']}:{g['name']}",
                "architecture",
                "god-class",
                "complexity",
                "medium",
                f"God class {g['name']}",
                g["path"],
                g.get("start_line"),
                f"{g['name']}: {g['methods']} methods, {g['lines']} lines, coupled to {g['coupling']} types "
                f"(exceeds: {', '.join(g.get('exceeds', []))})",
            )  # fmt: skip
        )
    for m in f.get("modules") or []:
        if m.get("zone") == "pain" and m.get("ca", 0) >= 5 and _in_scope([m["module"]], scope):
            out.append(
                Candidate(
                    f"zone-pain:{m['module']}",
                    "architecture",
                    "zone-of-pain",
                    "coupling",
                    "low",
                    f"{m['module']} is stable and concrete (zone of pain)",
                    m["module"],
                    None,
                    f"{m['module']}: Ca={m['ca']} Ce={m['ce']} I={m['instability']} A={m['abstractness']} "
                    f"D={m['distance']}",
                )  # fmt: skip
            )
    return out


def security_candidates(hits: list[scanners.ScanHit], vulns: list[dict[str, Any]]) -> list[Candidate]:
    out = [
        Candidate(
            f"{h.rule}:{h.path}:{h.line}",
            "security",
            h.rule,
            h.category,
            h.severity,
            h.title + (" (in a test or fixture file)" if h.in_test else ""),
            h.path,
            h.line,
            f"{h.path}:{h.line}: {h.snippet}",
            backfill=h.rule in BACKFILL_RULES and not h.in_test,
        )  # fmt: skip
        for h in hits
    ]
    for v in vulns:
        out.append(
            Candidate(
                f"osv:{v['name']}:{v['version']}",
                "security",
                "osv",
                "dependency",
                "high",
                f"Known vulnerabilities in {v['name']} {v['version']}",
                v["manifest"],
                None,
                f"{v['ecosystem']} package {v['name']}=={v['version']} in {v['manifest']}: "
                + ", ".join(v["vulns"]),
            )  # fmt: skip
        )
    return out


def feasibility_candidates(
    f: dict[str, Any], plan: dict[str, Any] | None, diff: list[DiffFile], test_paths: set[str]
) -> list[Candidate]:
    out: list[Candidate] = []
    s = f.get("summary", {})

    def add(key: str, title: str, content: str, severity: str = "low") -> None:
        out.append(
            Candidate(key, "feasibility", key.split(":")[0], "risk", severity, title, None, None, content)
        )

    add(
        "tests:ratio",
        "Test coverage proxy",
        f"{s.get('test_files', 0)} test files for {s.get('code_files', 0)} code files.",
    )
    hot = (f.get("hotspots") or {}).get("items", [])[:8]
    if hot:
        lines = []
        for h in hot:
            stem = posixpath.splitext(posixpath.basename(h["path"]))[0].lower()
            tested = any(stem and stem in posixpath.basename(t).lower() for t in test_paths)
            test_note = "has a matching test file" if tested else "no matching test file"
            lines.append(
                f"{h['path']}: {h['commits']} commits, complexity {h['complexity']}, "
                f"score {h['score']}, {test_note}"
            )
        add("hotspots:top", "Change hotspots (churn × complexity)", "\n".join(lines))
    long_fns = (f.get("long_functions") or [])[:8]
    if long_fns:
        body = "\n".join(
            f"{x['name']} in {x['path']}:{x.get('start_line')}: {x['lines']} lines" for x in long_fns
        )
        add("long-functions:top", "Long functions", body)
    deps = f.get("dependencies") or {}
    unpinned, conflicts = deps.get("unpinned", []), deps.get("conflicts", [])
    if unpinned or conflicts:
        names = ", ".join(d["name"] for d in unpinned[:15])
        add(
            "deps:hygiene",
            "Dependency hygiene",
            f"{len(unpinned)} unpinned and {len(conflicts)} conflicting dependency declarations: {names}",
        )
    if plan:
        p = plan.get("plan", {})
        tasks = p.get("tasks", [])
        big = [t["id"] for t in tasks if t.get("estimate_hours", 0) > 8]
        tests = [t for t in tasks if t.get("kind") == "test"]
        mig = [t for t in tasks if t.get("kind") in ("schema", "migration")]
        stats = plan.get("review", {}).get("stats", {})
        body = (
            f"{len(tasks)} tasks, {p.get('total_hours')} h total (confidence {p.get('effort_confidence')}); "
            f"{len(big)} tasks over 8 h ({', '.join(big) or 'none'}); {len(tests)} test tasks; "
            f"{len(mig)} schema/migration tasks; plan review: {stats.get('errors', 0)} errors, "
            f"{stats.get('requirements_covered')}/{stats.get('requirements')} requirements covered."
        )
        add("plan:shape", "Plan shape", body, "medium" if big or not tests else "low")
    if diff:
        added = sum(len(d.added) for d in diff)
        removed = sum(d.removed for d in diff)
        tests_changed = [d.path for d in diff if scanners.TEST_PATH.search(d.path)]
        migrations = [d.path for d in diff if re.search(r"migrat|schema|\.sql$", d.path, re.I)]
        body = (
            f"{len(diff)} files, +{added} −{removed} lines; test files changed: {len(tests_changed)} "
            f"({', '.join(tests_changed[:8]) or 'none'}); "
            f"migrations/schema: {', '.join(migrations[:8]) or 'none'}."
        )
        add(
            "diff:shape",
            "Size and shape of the change",
            body,
            "medium" if not tests_changed and added > 50 else "low",
        )
    return out


# ------------------------------------------------------------------------------------- build


def _files(session: Session, sid: int) -> list[tuple[str, str, str | None]]:
    return [
        (p, c or "", lang)
        for p, c, lang in session.execute(
            select(File.path, File.content, File.language).where(File.snapshot_id == sid)
        )
    ]


def build(session: Session, repo_id: int, snapshot_id: int, spec: dict[str, Any]) -> Target:
    """spec: {"kind": "snapshot"} | {"kind": "plan", "plan_id": n} | {"kind": "diff", "base", "head"}."""
    kind = spec.get("kind", "snapshot")
    f = facts_mod.get_or_compute(session, snapshot_id)
    files = _files(session, snapshot_id)
    contents = {p: c for p, c, _ in files}
    test_paths = {p for p, _, _ in files if scanners.TEST_PATH.search(p)}
    warnings: list[str] = []
    plan: dict[str, Any] | None = None
    diff: list[DiffFile] = []
    scope: set[str] | None = None

    if kind == "snapshot":
        title = f"Repository review @ {(f.get('commit_sha') or 'working tree')[:10]}"
        description = (
            f"The whole repository: {f['summary']['files']} files, {f['summary']['lines']} lines, "
            f"{f['summary']['modules']} modules ("
            + ", ".join(f"{k} {v}" for k, v in f["summary"]["languages"].items())
            + ")."
        )
        hits = scanners.scan_files(files)
    elif kind == "plan":
        row = session.get(RequirementPlan, int(spec.get("plan_id") or 0))
        if row is None or row.repo_id != repo_id:
            raise TargetError("plan not found")
        if row.status != "done":
            raise TargetError(f"the plan is {row.status}")
        plan = row.output
        p = plan.get("plan", {})
        scope = {
            c["path"] for t in p.get("tasks", []) for c in t.get("changes", []) if c.get("action") != "create"
        }
        scope |= {a["path"] for a in plan.get("affected", []) if a.get("change") == "modify"}
        scope &= set(contents)
        title = f"Plan review: {row.title}"
        description = (
            "A requirements plan (Stage 5): the proposed tasks, file changes, risks and estimates.\n\n"
            + plan_text(plan)
        )
        hits = scanners.scan_files([x for x in files if x[0] in scope])
    elif kind == "diff":
        repo_path, _ = checkout_path(session, snapshot_id)
        if repo_path is None:
            raise TargetError("this repository has no git checkout to diff")
        base, head = str(spec.get("base") or ""), str(spec.get("head") or "HEAD")
        if not base:
            raise TargetError("a diff review needs a base ref")
        text, base_sha, head_sha = git_diff(repo_path, base, head)
        diff = parse_diff(text)
        if not diff:
            raise TargetError(f"no changes between {base} and {head}")
        spec = {**spec, "base_sha": base_sha, "head_sha": head_sha}
        scope = {d.path for d in diff if d.status != "deleted" and d.path in contents}
        title = f"Diff review: {base}…{head}"
        description = (
            f"Changes from `{base}` ({base_sha[:10]}) to `{head}`"
            + (f" ({head_sha[:10]})" if head_sha != WORKTREE else " (uncommitted working tree)")
            + f": {len(diff)} files, +{sum(len(d.added) for d in diff)} "
            + f"−{sum(d.removed for d in diff)} lines.\n"
            + "\n".join(f"- {d.status} `{d.path}` (+{len(d.added)} −{d.removed})" for d in diff[:60])
        )
        # only what the change adds: the scanned text keeps new-file line numbers
        added = []
        lang = {p: lng for p, _, lng in files}
        for d in diff:
            if d.added:
                last = max(d.added)
                added.append(
                    (d.path, "\n".join(d.added.get(i, "") for i in range(1, last + 1)), lang.get(d.path))
                )
        hits = scanners.scan_files(added)
        if any(d.path not in contents and d.status != "deleted" for d in diff):
            warnings.append("some changed files are not in the index (new, ignored or not yet re-indexed)")
    else:
        raise TargetError(f"unknown review target {kind!r}")

    vulns: list[dict[str, Any]] = []
    if get_settings().review_osv_lookup:
        pkgs = session.execute(
            select(Package.ecosystem, Package.name, Package.version, Package.manifest_path).where(
                Package.snapshot_id == snapshot_id
            )
        ).all()
        try:
            vulns = scanners.osv_lookup([tuple(p) for p in pkgs])  # type: ignore[misc]
        except Exception as e:  # noqa: BLE001 - an outage must not fail the review
            warnings.append(f"OSV lookup failed: {type(e).__name__}")

    candidates = (
        architecture_candidates(f, contents, scope)
        + security_candidates(hits, vulns)
        + feasibility_candidates(f, plan, diff, test_paths)
    )
    return Target(kind, title, description, scope, f, candidates, plan, diff, spec, warnings)


def plan_text(plan: dict[str, Any], max_chars: int = 12_000) -> str:
    p = plan.get("plan", {})
    lines = [f"Approach: {p.get('approach', '')}"]
    for r in plan.get("requirements", []):
        lines.append(f"{r['id']} ({r['kind']}, {r['priority']}): {r['text']}")
    for t in p.get("tasks", []):
        lines.append(
            f"{t['id']} [{t.get('kind')}, {t.get('estimate_hours')} h, risk {t.get('risk')}] {t['title']}: "
            f"{t.get('description', '')} (implements {', '.join(t.get('requirement_ids', []))}; "
            f"after {', '.join(t.get('depends_on', [])) or 'nothing'})"
        )
        for c in t.get("changes", []):
            lines.append(
                f"  - {c['action']} {c['path']}"
                + (f" symbols {', '.join(c.get('symbols', []))}" if c.get("symbols") else "")
                + (f" adds {', '.join(c.get('new_symbols', []))}" if c.get("new_symbols") else "")
                + (f": {c.get('summary')}" if c.get("summary") else "")
            )
    for key in ("data_changes", "api_changes", "test_strategy"):
        if p.get(key):
            lines.append(f"{key}: " + "; ".join(p[key]))
    for r in p.get("risks", []):
        lines.append(
            f"risk ({r.get('likelihood')}/{r.get('impact')}): {r.get('risk')}; "
            f"mitigation: {r.get('mitigation')}"
        )
    return "\n".join(lines)[:max_chars]
