"""Deterministic security checks: hard-coded secrets, injection sinks, unsafe deserialization,
weak settings, and (opt-in) known vulnerabilities in pinned dependencies via OSV.

These are *candidates*: the security reviewer confirms or dismisses each one against the code,
and the synthesizer keeps high-precision ones the model ignored. Line-based regexes over the
indexed file contents; repository code is never executed.

Secrets are always masked (`h7G…(16 chars)`): the full value never enters evidence, prompts,
the database or the UI.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import asdict, dataclass
from typing import Any

import httpx

TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__|spec|fixtures?|examples?)(/|$)|(^|/)test_[^/]+$|[._-](test|spec)\.\w+$", re.I
)
COMMENT = re.compile(r"^\s*(#|//|\*|/\*|<!--)")


@dataclass
class ScanHit:
    rule: str
    category: str  # secret | injection | deserialization | crypto | config | dependency
    severity: str  # critical | high | medium | low
    title: str
    path: str
    line: int
    snippet: str  # masked for secrets
    in_test: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ------------------------------------------------------------------------------------ secrets

_SECRET_NAME = (
    r"(?:password|passwd|pwd|secret|api[_-]?key|apikey|token|access[_-]?key|private[_-]?key"
    r"|client[_-]?secret|auth[_-]?key|signing[_-]?key)"
)
_ASSIGN = re.compile(
    rf"""(?ix)\b(?P<name>[\w.-]*{_SECRET_NAME}[\w-]*)["']?\s*(?::=|=|:|=>)\s*(?:[rbuf]?)["'](?P<value>[^"'\s]{{8,}})["']"""
)
_PROVIDER = [
    ("aws-access-key", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"), "AWS access key id"),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"), "GitHub token"),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), "Slack token"),
    (
        "private-key",
        re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"),
        "private key",
    ),
]
_URL_CREDS = re.compile(r"\b[a-z][a-z0-9+.-]{1,20}://[^\s:/@'\"]+:(?P<value>[^\s@/'\"]{4,})@[^\s'\"]+", re.I)
_PLACEHOLDER = re.compile(
    r"\$\{|\{\{|<[^>]*>|^\*+$|changeme|change_me|example|placeholder|your[_-]|dummy|xxxx|redacted|"
    r"^(?:none|null|true|false|password|secret|token)$|os\.environ|getenv|process\.env",
    re.I,
)


def mask(value: str) -> str:
    return f"{value[:3]}…({len(value)} chars)"


def entropy(s: str) -> float:
    if not s:
        return 0.0
    counts = Counter(s)
    return -sum(c / len(s) * math.log2(c / len(s)) for c in counts.values())


def _looks_secret(value: str) -> bool:
    if _PLACEHOLDER.search(value) or len(set(value)) < 5:
        return False
    classes = sum(bool(re.search(p, value)) for p in (r"[a-z]", r"[A-Z]", r"\d", r"[^A-Za-z0-9]"))
    return entropy(value) >= 3.0 and classes >= 2


def scan_secrets(path: str, text: str) -> list[ScanHit]:
    hits: list[ScanHit] = []
    in_test = bool(TEST_PATH.search(path))
    for n, line in enumerate(text.splitlines(), start=1):
        if len(line) > 2_000:
            continue
        for rule, rx, what in _PROVIDER:
            m = rx.search(line)
            if m:
                hits.append(
                    ScanHit(
                        rule,
                        "secret",
                        "low" if in_test else "critical",
                        f"Hard-coded {what}",
                        path,
                        n,
                        line.replace(m.group(0), mask(m.group(0))).strip()[:200],
                        in_test,
                    )  # fmt: skip
                )
        for m in _ASSIGN.finditer(line):
            v = m.group("value")
            if _looks_secret(v):
                hits.append(
                    ScanHit(
                        "hardcoded-secret",
                        "secret",
                        "low" if in_test else "high",
                        f"Hard-coded secret in `{m.group('name')}`",
                        path,
                        n,
                        line.replace(v, mask(v)).strip()[:200],
                        in_test,
                    )  # fmt: skip
                )
        m2 = _URL_CREDS.search(line)
        if m2 and not _PLACEHOLDER.search(m2.group("value")):
            v = m2.group("value")
            hits.append(
                ScanHit(
                    "url-credentials",
                    "secret",
                    "low" if in_test else "high",
                    "Credentials embedded in a connection URL",
                    path,
                    n,
                    line.replace(v, mask(v)).strip()[:200],
                    in_test,
                )  # fmt: skip
            )
    return hits


# ---------------------------------------------------------------------------------- code sinks

# SQL structure, not a bare keyword ("Please select an option" is not SQL)
_SQL = (
    r"(?:SELECT\s+(?:DISTINCT\s+)?(?:\*|[\w.()*]+(?:\s+AS\s+\w+)?(?:\s*,\s*[\w.()*]+(?:\s+AS\s+\w+)?)*)\s+FROM\s+(?=[\w{$])"
    r"|INSERT\s+INTO\s+\w|UPDATE\s+\w+\s+SET\s|DELETE\s+FROM\s+\w|(?:DROP|ALTER|TRUNCATE)\s+TABLE\s)"
)
# a quoted string containing SQL; the other quote kind may appear inside ("… name = '{x}'")
_SQL_STR = rf"""(?P<q>["'])(?:(?!(?P=q)).)*\b{_SQL}(?:(?!(?P=q)).)*"""
JS = "javascript typescript"
_SINKS: list[tuple[str, str, str, str, str, re.Pattern[str]]] = [
    # (rule, category, severity, title, languages ('' = any), pattern)
    ("sql-fstring", "injection", "high", "SQL built with an f-string (SQL injection)", "python",
     re.compile(rf"""(?i)\bf{_SQL_STR}\{{""")),
    ("sql-format", "injection", "high", "SQL built with % or .format() (SQL injection)", "python",
     re.compile(rf"""(?i){_SQL_STR}(?P=q)\s*(?:%\s*[\w(]|\.format\()""")),
    ("sql-concat", "injection", "high", "SQL built by string concatenation (SQL injection)", "",
     re.compile(rf"""(?i){_SQL_STR}(?P=q)\s*\+\s*[A-Za-z_]""")),
    ("sql-template", "injection", "high", "SQL built with a template literal (SQL injection)", JS,
     re.compile(rf"""(?i)`[^`]*\b{_SQL}[^`]*\$\{{""")),
    ("shell-true", "injection", "high", "subprocess with shell=True (command injection)", "python",
     re.compile(r"\bsubprocess\.\w+\(.*shell\s*=\s*True")),
    ("os-system", "injection", "high", "os.system / os.popen runs a shell command", "python",
     re.compile(r"\bos\.(?:system|popen)\(")),
    ("child-process-exec", "injection", "high", "child_process.exec runs a shell command", JS,
     re.compile(r"\b(?:child_process\.)?exec(?:Sync)?\(\s*[`'\"].*(?:\$\{|\+)")),
    ("runtime-exec", "injection", "medium", "Runtime.exec runs an external command", "java",
     re.compile(r"Runtime\.getRuntime\(\)\.exec\(")),
    ("eval", "injection", "high", "eval / exec of dynamic code", "python " + JS,
     re.compile(r"(?<![\w.])(?:eval|exec)\(\s*(?![\"'`]\s*[\"'`])[^)]")),
    ("pickle", "deserialization", "high", "pickle / marshal deserialization of data", "python",
     re.compile(r"\b(?:pickle|cPickle|marshal|dill)\.loads?\(")),
    ("yaml-load", "deserialization", "medium", "yaml.load without SafeLoader", "python",
     re.compile(r"\byaml\.load\((?!.*Safe)")),
    ("java-deserialize", "deserialization", "medium", "Java deserialization (ObjectInputStream)", "java",
     re.compile(r"new\s+ObjectInputStream\(")),
    ("tls-verify-off", "config", "medium", "TLS certificate verification disabled", "python",
     re.compile(r"\bverify\s*=\s*False\b")),
    ("weak-hash", "crypto", "low", "MD5 / SHA-1 used (weak for security purposes)", "python",
     re.compile(r"\bhashlib\.(?:md5|sha1)\(")),
    ("debug-on", "config", "medium", "Debug mode enabled in application code", "python",
     re.compile(r"\b(?:app\.run\(.*debug\s*=\s*True|DEBUG\s*=\s*True)\b")),
]  # fmt: skip


def scan_code(path: str, text: str, language: str | None) -> list[ScanHit]:
    lang = (language or "").lower()
    in_test = bool(TEST_PATH.search(path))
    hits: list[ScanHit] = []
    for n, line in enumerate(text.splitlines(), start=1):
        if len(line) > 2_000 or COMMENT.match(line):
            continue
        for rule, cat, sev, title, langs, rx in _SINKS:
            if langs and lang not in langs.split():
                continue
            if rx.search(line):
                hits.append(
                    ScanHit(rule, cat, "low" if in_test else sev, title, path, n, line.strip()[:200], in_test)
                )
    return hits


def scan_files(files: list[tuple[str, str, str | None]], max_hits: int = 200) -> list[ScanHit]:
    """files: (path, content, language). Non-test hits first, then by severity."""
    hits: list[ScanHit] = []
    for path, text, lang in files:
        hits += scan_secrets(path, text)
        hits += scan_code(path, text, lang)
    rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    hits.sort(key=lambda h: (h.in_test, rank.get(h.severity, 4), h.path, h.line))
    return hits[:max_hits]


# ------------------------------------------------------------------------------------- OSV

_OSV_ECOSYSTEM = {
    "pypi": "PyPI",
    "npm": "npm",
    "maven": "Maven",
    "go": "Go",
    "cargo": "crates.io",
    "nuget": "NuGet",
}
_EXACT = re.compile(r"^(?:==|=)?\s*v?(\d+(?:\.[\w-]+)*)$")


def osv_lookup(
    packages: list[tuple[str, str, str | None, str]], timeout: float = 15.0
) -> list[dict[str, Any]]:
    """Known vulnerabilities for exactly pinned packages: (ecosystem, name, version, manifest).
    Sends package names and versions to api.osv.dev, so callers gate it behind a setting."""
    queries, meta = [], []
    for eco, name, version, manifest in packages:
        m = _EXACT.match((version or "").strip())
        if eco in _OSV_ECOSYSTEM and m:
            queries.append(
                {"package": {"name": name, "ecosystem": _OSV_ECOSYSTEM[eco]}, "version": m.group(1)}
            )
            meta.append((eco, name, m.group(1), manifest))
    if not queries:
        return []
    r = httpx.post("https://api.osv.dev/v1/querybatch", json={"queries": queries[:500]}, timeout=timeout)
    r.raise_for_status()
    out = []
    for (eco, name, version, manifest), res in zip(meta, r.json().get("results", []), strict=False):
        ids = [v["id"] for v in res.get("vulns") or []]
        if ids:
            out.append(
                {"ecosystem": eco, "name": name, "version": version, "manifest": manifest, "vulns": ids[:10]}
            )
    return out
