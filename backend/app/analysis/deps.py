"""Dependency hygiene from the parsed manifests: version conflicts, duplicate declarations,
unpinned versions, declared-but-never-imported packages and (opt-in) outdated majors.

The registry lookup is off by default (`ANALYSIS_CHECK_REGISTRY`): it sends the repository's
package names to PyPI / npm.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass
class PackageRow:
    ecosystem: str
    name: str
    version: str | None
    scope: str
    manifest_path: str


def _norm(name: str) -> str:
    return name.lower().replace("_", "-")


def _comparable(version: str | None) -> bool:
    return bool(version) and "$" not in (version or "")


def _major(spec: str | None) -> int | None:
    m = re.search(r"\d+", spec or "")
    return int(m.group(0)) if m else None


def analyse(packages: list[PackageRow], imported: set[str], check_registry: bool = False) -> dict[str, Any]:
    """imported: names of packages some indexed file imports (from depends_on edges)."""
    by_name: dict[tuple[str, str], list[PackageRow]] = defaultdict(list)
    for p in packages:
        by_name[(p.ecosystem, _norm(p.name))].append(p)

    conflicts, duplicates = [], []
    for (eco, _), rows in sorted(by_name.items()):
        # unresolved build properties (${x.version}) can't be compared, so they never conflict
        versions = sorted({r.version for r in rows if r.version and _comparable(r.version)})
        if len({r.manifest_path for r in rows}) > 1 and len(versions) > 1:
            conflicts.append(
                {
                    "ecosystem": eco,
                    "name": rows[0].name,
                    "versions": [
                        {"version": r.version, "manifest": r.manifest_path, "scope": r.scope} for r in rows
                    ],
                }
            )
        per_manifest: dict[str, set[str]] = defaultdict(set)
        for r in rows:
            per_manifest[r.manifest_path].add(r.scope)
        for manifest, scopes in per_manifest.items():
            if len(scopes) > 1:
                duplicates.append(
                    {"ecosystem": eco, "name": rows[0].name, "manifest": manifest, "scopes": sorted(scopes)}
                )

    unpinned = [
        {"ecosystem": p.ecosystem, "name": p.name, "version": p.version, "manifest": p.manifest_path}
        for p in packages
        if p.scope == "prod" and (not p.version or p.version.strip() in ("*", "latest", "x"))
    ]
    imported_norm = {_norm(n) for n in imported}
    # only judge ecosystems where import resolution demonstrably works (some package is linked)
    linked_ecos = {p.ecosystem for p in packages if _norm(p.name) in imported_norm}
    unused = [
        {"ecosystem": p.ecosystem, "name": p.name, "manifest": p.manifest_path}
        for p in packages
        if p.scope == "prod"
        and p.ecosystem in linked_ecos
        and _norm(p.name) not in imported_norm
        and not p.name.startswith("@types/")
    ]
    out: dict[str, Any] = {
        "total": len(packages),
        "by_ecosystem": _count(packages),
        "conflicts": conflicts,
        "duplicates": duplicates,
        "unpinned": unpinned,
        "possibly_unused": unused,
        "possibly_unused_note": "no import of the package was found; it may still be used by a CLI, "
        "a plugin system or a different import name (e.g. pyyaml → yaml)",
    }
    out["outdated"] = _outdated(packages) if check_registry else None
    return out


def _count(packages: list[PackageRow]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for p in packages:
        out[p.ecosystem][p.scope] += 1
    return {k: dict(v) for k, v in out.items()}


def _latest(client: httpx.Client, eco: str, name: str) -> str | None:
    try:
        if eco == "pypi":
            r = client.get(f"https://pypi.org/pypi/{name}/json")
            return r.json()["info"]["version"] if r.status_code == 200 else None
        if eco == "npm":
            r = client.get(f"https://registry.npmjs.org/{name}/latest")
            return r.json().get("version") if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError, KeyError):
        return None
    return None


def _outdated(packages: list[PackageRow], limit: int = 80) -> list[dict[str, Any]]:
    out = []
    seen: set[tuple[str, str]] = set()
    with httpx.Client(timeout=5.0, headers={"User-Agent": "arch-assistant-analysis"}) as client:
        for p in packages:
            key = (p.ecosystem, _norm(p.name))
            if key in seen or p.ecosystem not in ("pypi", "npm") or len(seen) >= limit:
                continue
            seen.add(key)
            cur, latest = _major(p.version), None
            if cur is None:
                continue
            latest = _latest(client, p.ecosystem, p.name)
            lm = _major(latest)
            if lm is not None and lm > cur:
                out.append(
                    {
                        "ecosystem": p.ecosystem,
                        "name": p.name,
                        "declared": p.version,
                        "latest": latest,
                        "majors_behind": lm - cur,
                        "manifest": p.manifest_path,
                    }
                )
    return sorted(out, key=lambda r: -r["majors_behind"])
