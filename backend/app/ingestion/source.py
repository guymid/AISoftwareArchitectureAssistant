"""Obtaining a repository checkout (git clone or local path).

Security: repositories are untrusted. We only accept https:// URLs (no ssh, file://, or ext::
transports, which can execute commands), never run hooks, and never execute repository code.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.core.config import get_settings

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


class SourceError(ValueError):
    pass


@dataclass
class Checkout:
    path: Path
    commit_sha: str | None
    branch: str | None


def classify_source(source: str) -> str:
    source = source.strip()
    parsed = urlparse(source)
    if parsed.scheme in ("http", "https"):
        if parsed.scheme != "https":
            raise SourceError("Only https:// git URLs are allowed")
        if not parsed.hostname:
            raise SourceError("Invalid URL")
        if parsed.username or parsed.password:
            raise SourceError("Credentials in URLs are not allowed")
        return "git_url"
    if "::" in source or parsed.scheme in ("ext", "file", "ssh", "git"):
        raise SourceError("Unsupported git transport; use an https:// URL or a local path")
    if not get_settings().allow_local_repo_paths:
        raise SourceError("Local repository paths are disabled")
    p = Path(source).expanduser()
    if not p.is_dir():
        raise SourceError(f"Local path does not exist or is not a directory: {source}")
    return "local_path"


def default_name(source: str) -> str:
    tail = source.rstrip("/\\").replace("\\", "/").split("/")[-1]
    tail = tail.removesuffix(".git") or "repo"
    return _SAFE_NAME.sub("-", tail)[:100]


def _git_sha(path: Path) -> tuple[str | None, str | None]:
    try:
        import git

        repo = git.Repo(path, search_parent_directories=False)
        sha = repo.head.commit.hexsha
        try:
            branch = repo.active_branch.name
        except TypeError:  # detached head
            branch = None
        return sha, branch
    except Exception:  # noqa: BLE001
        return None, None


def obtain_checkout(repo_id: int, source: str, source_type: str, branch: str | None) -> Checkout:
    if source_type == "local_path":
        path = Path(source).expanduser().resolve()
        sha, active = _git_sha(path)
        return Checkout(path, sha, active)

    from app.core.gitsafe import GitError, run_git

    dest = get_settings().workspace_dir / f"repo-{repo_id}"
    depth = str(max(1, get_settings().clone_depth))  # history for hotspots (churn) and git_history
    # only the https transport, for this invocation and any submodule/redirect it triggers
    proto = ["-c", "protocol.allow=never", "-c", "protocol.https.allow=always"]
    try:
        if (dest / ".git").is_dir():
            fetch = ["fetch", "--depth", depth, "--no-tags", "origin", branch or "HEAD"]
            run_git(dest, [*proto, *fetch], timeout=600)
            run_git(dest, ["reset", "--hard", "FETCH_HEAD"], timeout=120)
        else:
            if dest.exists():
                shutil.rmtree(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            args = [*proto, "clone", "--depth", depth, "--single-branch", "--no-tags"]
            if branch:
                args += ["--branch", branch]
            run_git(dest.parent, [*args, "--", source, str(dest)], timeout=600)
    except GitError as e:
        raise SourceError(f"git clone/fetch failed: {e}") from e
    sha, active = _git_sha(dest)
    return Checkout(dest, sha, active or branch)


def checkout_path(session: Any, snapshot_id: int) -> tuple[Path | None, str | None]:
    """(git working tree, commit sha) of a snapshot; the path is None if it has no git history."""
    from app.models import Repository, Snapshot

    snap = session.get(Snapshot, snapshot_id)
    if snap is None:
        return None, None
    repo = session.get(Repository, snap.repo_id)
    if repo is None:
        return None, snap.commit_sha
    if repo.source_type == "local_path":
        path = Path(repo.source)
    else:
        path = get_settings().workspace_dir / f"repo-{repo.id}"
    return (path if (path / ".git").exists() else None), snap.commit_sha


def remove_checkout(repo_id: int) -> None:
    dest = get_settings().workspace_dir / f"repo-{repo_id}"
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
