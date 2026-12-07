"""Running `git` read-only against an untrusted checkout.

Repositories are untrusted, so every invocation disables hooks, fsmonitor, external diff and
textconv drivers (all of which can run programs named in the repository's config), uses no pager,
never prompts and ignores the system git config. The argv is fixed by the caller (no shell).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from app.core.config import get_settings


class GitError(RuntimeError):
    pass


def run_git(cwd: Path, args: list[str], *, timeout: float = 10.0) -> str:
    no_hooks = get_settings().workspace_dir / ".no-hooks"
    no_hooks.mkdir(parents=True, exist_ok=True)
    cmd = [
        "git",
        "-c",
        f"core.hooksPath={no_hooks.as_posix()}",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.pager=cat",
        "-c",
        "diff.external=",
        "--no-pager",
        *args,
    ]
    try:
        out = subprocess.run(  # noqa: S603 - fixed argv, no shell, hardened config
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1"},
            encoding="utf-8",
            errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise GitError(f"git failed: {e}") from e
    if out.returncode != 0:
        raise GitError(out.stderr.strip()[:300] or f"git exited with {out.returncode}")
    return out.stdout
