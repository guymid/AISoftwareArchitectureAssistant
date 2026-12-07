"""Change history (churn) and hotspots: files that change often *and* are complex.

Churn comes from `git log --numstat` over the last N commits up to the snapshot's commit, run with
the hardened git wrapper. Shallow clones are fetched with `clone_depth` commits; when a checkout
has no usable history the hotspot section says so instead of guessing.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from app.core.gitsafe import GitError, run_git


def churn(path: Path, sha: str | None, max_commits: int) -> tuple[dict[str, dict[str, int]], int]:
    """({file: {commits, lines}}, commits scanned)."""
    args = [
        "log",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--no-renames",
        f"-n{max_commits}",
        "--format=@@%H",
        "--numstat",
    ]
    if sha:
        args.append(sha)
    out = run_git(path, args, timeout=30)
    commits: Counter[str] = Counter()
    lines: Counter[str] = Counter()
    n = 0
    for line in out.splitlines():
        if line.startswith("@@"):
            n += 1
            continue
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        add, rem, file = parts
        commits[file] += 1
        if add.isdigit() and rem.isdigit():
            lines[file] += int(add) + int(rem)
    return {f: {"commits": c, "lines": lines[f]} for f, c in commits.items()}, n


def hotspots(
    checkout: Path | None,
    sha: str | None,
    complexity: dict[str, int],
    max_commits: int,
    top: int = 15,
) -> dict[str, Any]:
    """Score = (commits / max commits) × (complexity / max complexity), over indexed code files."""
    if checkout is None:
        return {"available": False, "reason": "no git history for this repository", "items": []}
    try:
        ch, n = churn(checkout, sha, max_commits)
    except GitError as e:
        return {"available": False, "reason": f"git log failed: {e}", "items": []}
    if n < 2:
        return {
            "available": False,
            "reason": f"only {n} commit(s) of history (shallow clone?)",
            "commits_scanned": n,
            "items": [],
        }
    rows = [(p, ch[p]["commits"], ch[p]["lines"], c) for p, c in complexity.items() if p in ch]
    if not rows:
        return {"available": True, "commits_scanned": n, "items": []}
    max_commits_f = max(r[1] for r in rows)
    max_cx = max(r[3] for r in rows) or 1
    scored: list[dict[str, Any]] = [
        {
            "path": p,
            "commits": cm,
            "lines_changed": ln,
            "complexity": cx,
            "score": round((cm / max_commits_f) * (cx / max_cx), 3),
        }
        for p, cm, ln, cx in rows
    ]
    scored.sort(key=lambda r: (-r["score"], r["path"]))
    return {"available": True, "commits_scanned": n, "items": [r for r in scored if r["score"] > 0][:top]}
