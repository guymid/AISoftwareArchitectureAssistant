"""Coupling and size metrics: Martin's package metrics, god classes, long functions, complexity.

Pure functions over plain rows (no DB), so they are unit tested on hand-built graphs.

Module = the directory a file lives in (a package in Python/Java/Go terms). Martin defines Ca/Ce
over classes; here they count *files*:

* Ce (efferent) = files outside the module that its files import
* Ca (afferent) = files outside the module that import its files
* I = Ce / (Ca + Ce)          instability, 0 = stable, 1 = unstable (None if isolated)
* A = abstract types / types   abstractness (interfaces, protocols, ABCs, abstract classes)
* D = |A + I - 1|              distance from the main sequence
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

TYPE_KINDS = {"class", "interface", "struct", "trait", "record", "enum", "type"}
# types counted for abstractness (Martin counts classes and interfaces; enums/type aliases are data)
A_KINDS = {"class", "interface", "struct", "trait", "record"}
# TypeScript interfaces are mostly structural data shapes; only implemented ones count as abstract
STRUCTURAL_LANGS = {"typescript", "tsx", "javascript"}
CLASS_KINDS = {"class", "struct", "record"}
ABSTRACT_KINDS = {"interface", "trait", "protocol"}
ABSTRACT_BASES = {"abc", "abcmeta", "protocol", "metaclass=abcmeta", "metaclass=abc.abcmeta"}

# god class: at least two of these, or one at twice the threshold (all shown with the result)
GOD_CLASS = {"methods": 20, "lines": 500, "coupling": 12}
LONG_FUNCTION_LINES = 80
ZONE = {
    "pain_max_i": 0.3,
    "pain_max_a": 0.3,
    "min_ca": 3,
    "useless_min_i": 0.7,
    "useless_min_a": 0.7,
    "useless_min_types": 2,
}


@dataclass
class FileRow:
    id: int
    path: str
    language: str | None
    line_count: int
    content: str = ""


@dataclass
class SymRow:
    id: int
    file_id: int
    parent_id: int | None
    kind: str
    name: str
    qualified_name: str
    signature: str | None
    start_line: int
    end_line: int
    bases: list[str] = field(default_factory=list)

    @property
    def lines(self) -> int:
        return self.end_line - self.start_line + 1


def module_of(path: str) -> str:
    parent = str(PurePosixPath(path).parent)
    return "." if parent in ("", ".") else parent


def is_abstract(s: SymRow, language: str | None = None, implemented: set[int] | None = None) -> bool:
    if s.kind in ABSTRACT_KINDS:
        if language in STRUCTURAL_LANGS and s.kind == "interface":
            return implemented is not None and s.id in implemented
        return True
    if s.signature and re.search(r"\babstract\b", s.signature):
        return True
    return any(
        b.replace(" ", "").split(".")[-1].lower() in ABSTRACT_BASES
        or b.replace(" ", "").lower() in ABSTRACT_BASES
        for b in s.bases
    )


def module_metrics(
    files: list[FileRow],
    symbols: list[SymRow],
    imports: list[tuple[int, int]],
    inherits: list[tuple[int, int]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Returns (modules, module_edges). imports: (src file id, dst file id); inherits: (sub, base)
    symbol ids, used to tell implemented TypeScript interfaces from plain data shapes."""
    mod = {f.id: module_of(f.path) for f in files}
    lang = {f.id: f.language for f in files}
    implemented = {b for _, b in inherits or []}
    by_mod: dict[str, list[FileRow]] = defaultdict(list)
    for f in files:
        by_mod[mod[f.id]].append(f)
    efferent: dict[str, set[int]] = defaultdict(set)
    afferent: dict[str, set[int]] = defaultdict(set)
    edge_w: Counter[tuple[str, str]] = Counter()
    for a, b in imports:
        if a not in mod or b not in mod:
            continue
        ma, mb = mod[a], mod[b]
        if ma == mb:
            continue
        efferent[ma].add(b)
        afferent[mb].add(a)
        edge_w[(ma, mb)] += 1
    types: Counter[str] = Counter()
    abstract: Counter[str] = Counter()
    for s in symbols:
        if s.kind in A_KINDS and s.parent_id is None and s.file_id in mod:
            types[mod[s.file_id]] += 1
            if is_abstract(s, lang[s.file_id], implemented):
                abstract[mod[s.file_id]] += 1
    out: list[dict[str, Any]] = []
    for m, fs in by_mod.items():
        ce, ca = len(efferent[m]), len(afferent[m])
        inst = round(ce / (ca + ce), 3) if ca + ce else None
        abst = round(abstract[m] / types[m], 3) if types[m] else 0.0
        d = round(abs(abst + inst - 1), 3) if inst is not None else None
        zone = None
        if inst is not None:
            if inst <= ZONE["pain_max_i"] and abst <= ZONE["pain_max_a"] and ca >= ZONE["min_ca"]:
                zone = "pain"
            elif (
                inst >= ZONE["useless_min_i"]
                and abst >= ZONE["useless_min_a"]
                and types[m] >= ZONE["useless_min_types"]
            ):
                zone = "uselessness"
        out.append(
            {
                "module": m,
                "files": len(fs),
                "lines": sum(f.line_count for f in fs),
                "types": types[m],
                "abstract_types": abstract[m],
                "ca": ca,
                "ce": ce,
                "instability": inst,
                "abstractness": abst,
                "distance": d,
                "zone": zone,
            }
        )
    out.sort(key=lambda r: (-(r["ca"] + r["ce"]), r["module"]))
    edges = [{"src": a, "dst": b, "imports": n} for (a, b), n in sorted(edge_w.items())]
    return out, edges


def file_fan(files: list[FileRow], imports: list[tuple[int, int]], top: int = 15) -> dict[str, Any]:
    path = {f.id: f.path for f in files}
    fan_in: Counter[int] = Counter()
    fan_out: Counter[int] = Counter()
    for a, b in set(imports):
        if a in path and b in path:
            fan_out[a] += 1
            fan_in[b] += 1
    return {
        "fan_in": [{"path": path[i], "count": n} for i, n in fan_in.most_common(top)],
        "fan_out": [{"path": path[i], "count": n} for i, n in fan_out.most_common(top)],
    }


def god_classes(
    files: list[FileRow], symbols: list[SymRow], calls: list[tuple[int, int]], inherits: list[tuple[int, int]]
) -> list[dict[str, Any]]:
    by_id = {s.id: s for s in symbols}
    path = {f.id: f.path for f in files}

    def owner(sid: int) -> int:
        """The top-level type (or the symbol itself) a symbol belongs to."""
        s = by_id[sid]
        while s.parent_id is not None and s.parent_id in by_id:
            s = by_id[s.parent_id]
        return s.id

    methods: Counter[int] = Counter()
    for s in symbols:
        if s.parent_id is not None and s.kind in ("method", "function") and s.parent_id in by_id:
            methods[s.parent_id] += 1
    coupled: dict[int, set[int]] = defaultdict(set)
    for a, b in [*calls, *inherits]:
        if a not in by_id or b not in by_id:
            continue
        oa, ob = owner(a), owner(b)
        if oa != ob:
            coupled[oa].add(ob)
    out: list[dict[str, Any]] = []
    for s in symbols:
        if s.kind not in CLASS_KINDS or s.file_id not in path:
            continue
        vals = {"methods": methods[s.id], "lines": s.lines, "coupling": len(coupled[s.id])}
        over = [k for k, v in vals.items() if v >= GOD_CLASS[k]]
        double = [k for k, v in vals.items() if v >= 2 * GOD_CLASS[k]]
        if len(over) >= 2 or double:
            out.append(
                {
                    "name": s.qualified_name,
                    "path": path[s.file_id],
                    "start_line": s.start_line,
                    "end_line": s.end_line,
                    **vals,
                    "exceeds": over,
                }
            )
    out.sort(key=lambda r: (-(r["lines"] + 20 * r["methods"]), r["name"]))
    return out


def long_functions(files: list[FileRow], symbols: list[SymRow], top: int = 15) -> list[dict[str, Any]]:
    path = {f.id: f.path for f in files}
    rows: list[dict[str, Any]] = [
        {
            "name": s.qualified_name,
            "path": path[s.file_id],
            "start_line": s.start_line,
            "end_line": s.end_line,
            "lines": s.lines,
        }
        for s in symbols
        if s.kind in ("function", "method") and s.lines >= LONG_FUNCTION_LINES and s.file_id in path
    ]
    return sorted(rows, key=lambda r: -r["lines"])[:top]


_DECISION = re.compile(
    r"\b(?:if|elif|for|foreach|while|case|catch|except|when|and|or)\b|&&|\|\||\?\?|(?<![?.])\?(?![?.:])"
)
_COMMENT = re.compile(r"^\s*(#|//|\*|/\*)")


def complexity(content: str) -> int:
    """Cyclomatic-complexity proxy for a whole file: 1 + decision points on non-comment lines.
    Language-agnostic and approximate; used only to rank hotspots, never reported as exact."""
    n = 1
    for line in content.splitlines():
        if not _COMMENT.match(line):
            n += len(_DECISION.findall(line))
    return n
