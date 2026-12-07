"""Layer detection from folder and file naming conventions, and layer violations.

A file belongs to the layer named by the deepest path segment (or file stem) that matches a
convention, e.g. `src/shop/api/app.py` → presentation, `orders/repositories.py` → infrastructure.
Files that match nothing stay unassigned; the coverage is reported so a reader can tell how much
of the codebase the layer view describes.

Allowed direction (higher may depend on lower):

    presentation (4) → application (3) → infrastructure (2) → domain (1)

so a service may call a repository and a repository may use domain types (n-tier and hexagonal
both accept that), while domain → infrastructure, infrastructure → application and anything →
presentation are violations.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import PurePosixPath

LAYERS: dict[str, int] = {"presentation": 4, "application": 3, "infrastructure": 2, "domain": 1}

CONVENTIONS: dict[str, set[str]] = {
    "presentation": {
        "api",
        "apis",
        "routes",
        "routers",
        "router",
        "controllers",
        "controller",
        "handlers",
        "views",
        "view",
        "ui",
        "components",
        "pages",
        "web",
        "rest",
        "endpoints",
        "cli",
        "screens",
        "graphql",
        "resolvers",
        "presentation",
        "http",
        "interface",
        "interfaces",
    },
    "application": {
        "services",
        "service",
        "usecases",
        "use_cases",
        "use-cases",
        "usecase",
        "application",
        "app_services",
        "interactors",
        "commands",
        "queries",
        "workflows",
    },
    "infrastructure": {
        "repositories",
        "repository",
        "db",
        "database",
        "persistence",
        "dao",
        "daos",
        "infrastructure",
        "infra",
        "adapters",
        "adapter",
        "storage",
        "migrations",
        "gateways",
        "clients",
        "integrations",
        "orm",
        "data",
    },
    "domain": {
        "domain",
        "models",
        "model",
        "entities",
        "entity",
        "valueobjects",
        "value_objects",
        "value-objects",
        "aggregates",
    },
}
_LOOKUP = {name: layer for layer, names in CONVENTIONS.items() for name in names}


def layer_of(path: str) -> str | None:
    p = PurePosixPath(path)
    segments = [*p.parent.parts, p.stem]
    for seg in reversed(segments):
        s = seg.lower()
        if s in _LOOKUP:
            return _LOOKUP[s]
        # file-name suffixes: user_service.py, OrderRepository.java, orders.controller.ts
        for token in _tokens(seg):
            if token in _SUFFIX:
                return _SUFFIX[token]
    return None


_SUFFIX = {
    "controller": "presentation",
    "resolver": "presentation",
    "router": "presentation",
    "service": "application",
    "usecase": "application",
    "repository": "infrastructure",
    "dao": "infrastructure",
    "adapter": "infrastructure",
    "client": "infrastructure",
    "gateway": "infrastructure",
    "entity": "domain",
}


def _tokens(name: str) -> list[str]:
    parts = re.split(r"[._\-]", name)
    out: list[str] = []
    for part in parts:
        out += [t.lower() for t in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", part)]
    return out[-1:]  # only the last token counts as a role suffix


def is_violation(src_layer: str, dst_layer: str) -> bool:
    return LAYERS[src_layer] < LAYERS[dst_layer]


def analyse(paths: list[str], imports: list[tuple[str, str]], max_examples: int = 50) -> dict:
    """paths: code files; imports: (src path, dst path) file edges."""
    assigned = {p: layer_of(p) for p in paths}
    counts = Counter(v for v in assigned.values() if v)
    matrix: Counter[tuple[str, str]] = Counter()
    violations: list[dict[str, str]] = []
    n_violations = 0
    for src, dst in imports:
        a, b = assigned.get(src), assigned.get(dst)
        if not a or not b:
            continue
        matrix[(a, b)] += 1
        if is_violation(a, b):
            n_violations += 1
            if len(violations) < max_examples:
                violations.append({"src": src, "dst": dst, "src_layer": a, "dst_layer": b})
    return {
        "order": list(LAYERS),
        "files": dict(counts),
        "coverage": round(sum(counts.values()) / len(paths), 3) if paths else 0.0,
        "matrix": [{"src": a, "dst": b, "imports": n} for (a, b), n in sorted(matrix.items())],
        "violation_count": n_violations,
        "violations": violations,
        "assignment": {p: layer for p, layer in assigned.items() if layer},
    }
