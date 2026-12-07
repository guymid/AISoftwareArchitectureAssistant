"""Architecture fitness rules (ArchUnit-style), checked deterministically on every re-index.

Grammar (one rule per line; globs use gitignore syntax, so `ui/**` and `**/db/**` work):

    <glob> must not import <glob>
    <glob> may only import <glob>[, <glob> …]      (imports inside the source set are always allowed)
    <glob> must not depend on <package>[, <package> …]

Examples: `src/ui/** must not import src/db/**`, `domain/** may only import domain/**`,
`backend/app/rag/** must not depend on fastapi`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import pathspec

_RULE = re.compile(
    r"^\s*(?P<src>\S+)\s+(?P<verb>must\s+not\s+import|may\s+only\s+import|must\s+not\s+depend\s+on)\s+"
    r"(?P<dst>.+?)\s*$",
    re.I,
)


class RuleError(ValueError):
    pass


@dataclass(frozen=True)
class Rule:
    text: str
    kind: str  # forbid_import | allow_only | forbid_package
    src: str
    targets: tuple[str, ...]

    def _spec(self, globs: tuple[str, ...] | list[str]) -> pathspec.PathSpec:
        return pathspec.PathSpec.from_lines("gitignore", globs)

    def check(
        self,
        imports: list[tuple[str, str]],
        package_deps: list[tuple[str, str]],
        max_examples: int = 25,
    ) -> dict:
        src_spec = self._spec([self.src])
        violations: list[dict[str, str]] = []
        n = 0
        if self.kind == "forbid_package":
            wanted = {t.lower() for t in self.targets}
            for path, pkg in package_deps:
                if pkg.lower() in wanted and src_spec.match_file(path):
                    n += 1
                    if len(violations) < max_examples:
                        violations.append({"src": path, "dst": f"package:{pkg}"})
        else:
            dst_spec = self._spec(self.targets)
            for a, b in imports:
                if not src_spec.match_file(a):
                    continue
                hit = dst_spec.match_file(b)
                bad = hit if self.kind == "forbid_import" else not (hit or src_spec.match_file(b))
                if bad:
                    n += 1
                    if len(violations) < max_examples:
                        violations.append({"src": a, "dst": b})
        return {
            "rule": self.text,
            "kind": self.kind,
            "passed": n == 0,
            "violation_count": n,
            "violations": violations,
        }


def parse_rule(text: str) -> Rule:
    text = text.strip()
    m = _RULE.match(text)
    if not m:
        raise RuleError(
            "expected '<glob> must not import <glob>', '<glob> may only import <glob>[, …]' or "
            "'<glob> must not depend on <package>[, …]'"
        )
    verb = " ".join(m.group("verb").lower().split())
    kind = {
        "must not import": "forbid_import",
        "may only import": "allow_only",
        "must not depend on": "forbid_package",
    }[verb]
    targets = tuple(t.strip() for t in m.group("dst").split(",") if t.strip())
    if not targets:
        raise RuleError("the rule names no target")
    for g in (m.group("src"), *targets):
        if len(g) > 300 or "\x00" in g:
            raise RuleError(f"invalid pattern: {g[:40]}")
    if kind != "forbid_package":
        try:
            pathspec.PathSpec.from_lines("gitignore", [m.group("src"), *targets])
        except Exception as e:  # noqa: BLE001 - pathspec raises various errors on bad globs
            raise RuleError(f"invalid glob: {e}") from e
    return Rule(text=text, kind=kind, src=m.group("src"), targets=targets)


def check_all(
    rules: list[str], imports: list[tuple[str, str]], package_deps: list[tuple[str, str]]
) -> list[dict]:
    out = []
    for r in rules:
        try:
            out.append(parse_rule(r).check(imports, package_deps))
        except RuleError as e:
            out.append(
                {
                    "rule": r,
                    "kind": "invalid",
                    "passed": False,
                    "violation_count": 0,
                    "violations": [],
                    "error": str(e),
                }
            )
    return out
