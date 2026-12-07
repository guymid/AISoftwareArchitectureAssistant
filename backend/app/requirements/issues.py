"""Fetch a requirement from a GitHub issue URL.

Only `https://github.com/{owner}/{repo}/issues/{n}` is accepted; it is mapped to the public REST
API (`api.github.com`), so the URL never chooses the host that is contacted. Redirects are not
followed. The issue text is untrusted input: the graph treats it as data, never as instructions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

from app.core.config import get_settings

_ISSUE = re.compile(
    r"^https://github\.com/([A-Za-z0-9_.-]{1,100})/([A-Za-z0-9_.-]{1,100})/issues/(\d{1,9})/?$"
)
MAX_BODY_CHARS = 20_000


class IssueError(ValueError):
    pass


@dataclass
class Issue:
    url: str
    title: str
    body: str

    @property
    def text(self) -> str:
        return f"{self.title}\n\n{self.body}".strip()


def parse_issue_url(url: str) -> tuple[str, str, int]:
    m = _ISSUE.match(url.strip())
    if not m:
        raise IssueError("Only GitHub issue URLs are supported: https://github.com/OWNER/REPO/issues/N")
    return m.group(1), m.group(2), int(m.group(3))


def fetch_issue(url: str, timeout: float = 10.0) -> Issue:
    owner, repo, number = parse_issue_url(url)
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "arch-assistant"}
    token = get_settings().github_token
    if token is not None and token.get_secret_value():
        headers["Authorization"] = f"Bearer {token.get_secret_value()}"
    api = f"https://api.github.com/repos/{owner}/{repo}/issues/{number}"
    try:
        r = httpx.get(api, headers=headers, timeout=timeout, follow_redirects=False)
    except httpx.HTTPError as e:
        raise IssueError(f"could not reach GitHub: {type(e).__name__}") from e
    if r.status_code == 404:
        raise IssueError("issue not found (or the repository is private)")
    if r.status_code in (403, 429):
        raise IssueError("GitHub rate limit reached; set GITHUB_TOKEN or paste the text instead")
    if r.status_code != 200:
        raise IssueError(f"GitHub returned HTTP {r.status_code}")
    data = r.json()
    if "pull_request" in data:
        raise IssueError("that is a pull request, not an issue")
    body = str(data.get("body") or "")
    if len(body) > MAX_BODY_CHARS:
        body = body[:MAX_BODY_CHARS] + "\n… (truncated)"
    return Issue(
        url=f"https://github.com/{owner}/{repo}/issues/{number}",
        title=str(data.get("title") or ""),
        body=body,
    )
