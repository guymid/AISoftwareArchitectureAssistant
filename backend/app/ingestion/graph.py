"""Resolve raw imports, base classes and calls into graph edges.

Pure functions over plain data (no DB), so they are easy to unit test. Resolution is
best-effort and deliberately conservative: an edge is only created when the target is
unambiguous.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath


@dataclass
class FileInfo:
    key: int  # file id (or any unique key)
    path: str
    language: str | None
    imports: list[str]
    namespace: str | None = None


@dataclass
class SymbolInfo:
    key: int
    file_key: int
    name: str
    qualified_name: str
    kind: str
    bases: list[str] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class EdgeDraft:
    edge_type: str  # imports | inherits | calls | depends_on
    src_type: str
    src_key: int
    dst_type: str  # file | symbol | package
    dst_key: int | str  # package edges use the package name until persisted
    meta: tuple[tuple[str, str], ...] = ()


JS_LANGS = {"javascript", "typescript", "tsx"}
JS_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")


def _strip_jsonc(text: str) -> str:
    """tsconfig.json is JSON with comments and trailing commas."""
    out: list[str] = []
    i, n, in_str = 0, len(text), False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
            out.append(c)
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
            continue
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        else:
            out.append(c)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def ts_path_aliases(configs: dict[str, str]) -> list[tuple[str, list[str]]]:
    """`compilerOptions.paths` of every tsconfig/jsconfig, as (alias, [target]) with targets made
    relative to the repository root. A trailing `*` means "prefix" (`@libs/*` → `src/libs/*`).
    `extends` is not followed (best effort, like the rest of import resolution)."""
    out: list[tuple[str, list[str]]] = []
    for cfg_path, text in sorted(configs.items()):
        try:
            data = json.loads(_strip_jsonc(text))
        except (json.JSONDecodeError, ValueError):
            continue
        opts = data.get("compilerOptions") if isinstance(data, dict) else None
        if not isinstance(opts, dict) or not isinstance(opts.get("paths"), dict):
            continue
        base = posixpath.normpath(
            posixpath.join(posixpath.dirname(cfg_path), str(opts.get("baseUrl") or "."))
        )
        for alias, targets in opts["paths"].items():
            if not isinstance(targets, list):
                continue
            norm = [
                posixpath.normpath(posixpath.join(base, str(t))).lstrip("./") if str(t) not in ("*",) else ""
                for t in targets
                if isinstance(t, str)
            ]
            out.append((str(alias), [t.replace("\\", "/") for t in norm]))
    # longest alias first, so `@app/core/*` wins over `@app/*`
    return sorted(out, key=lambda a: -len(a[0]))


class ImportResolver:
    def __init__(
        self,
        files: list[FileInfo],
        go_module: str | None = None,
        ts_paths: list[tuple[str, list[str]]] | None = None,
    ) -> None:
        self.by_path = {f.path: f for f in files}
        self.go_module = go_module
        self.ts_paths = ts_paths or []
        # python: dotted module name -> path, for every suffix of the path (handles src/ layouts)
        self.py_modules: dict[str, list[str]] = defaultdict(list)
        # java/kotlin: fully qualified class path suffix -> path
        self.java_classes: dict[str, str] = {}
        # go/c#: directory -> files ; namespace -> files
        self.dirs: dict[str, list[str]] = defaultdict(list)
        self.namespaces: dict[str, list[str]] = defaultdict(list)
        for f in files:
            p = PurePosixPath(f.path)
            self.dirs[str(p.parent)].append(f.path)
            if f.namespace:
                self.namespaces[f.namespace].append(f.path)
            if f.language == "python":
                parts = list(p.with_suffix("").parts)
                if parts and parts[-1] == "__init__":
                    parts = parts[:-1]
                for i in range(len(parts)):
                    self.py_modules[".".join(parts[i:])].append(f.path)
            elif f.language == "java":
                self.java_classes[".".join(p.with_suffix("").parts)] = f.path

    # -- python ------------------------------------------------------------------------------
    def _python(self, src: FileInfo, spec: str) -> str | None:
        if spec.startswith("."):
            level = len(spec) - len(spec.lstrip("."))
            rest = spec[level:]
            base = PurePosixPath(src.path).parent
            for _ in range(level - 1):
                base = base.parent
            parts = [*base.parts, *rest.split(".")] if rest else list(base.parts)
            for cand in (
                "/".join(parts) + ".py",
                "/".join(parts) + "/__init__.py",
            ):
                if cand in self.by_path:
                    return cand
            return None
        candidates = self.py_modules.get(spec, [])
        if len(candidates) == 1:
            return candidates[0]
        if len(candidates) > 1:
            # prefer the shortest path (most "root" module), else ambiguous
            candidates = sorted(candidates, key=lambda c: (len(PurePosixPath(c).parts), c))
            if len(PurePosixPath(candidates[0]).parts) < len(PurePosixPath(candidates[1]).parts):
                return candidates[0]
        return None

    # -- js/ts --------------------------------------------------------------------------------
    def ts_alias(self, spec: str) -> list[str] | None:
        """Candidate base paths for a tsconfig-aliased import, or None if no alias matches."""
        for alias, targets in self.ts_paths:
            if alias.endswith("*"):
                prefix = alias[:-1]
                if spec.startswith(prefix):
                    rest = spec[len(prefix) :]
                    return [t[:-1] + rest if t.endswith("*") else posixpath.join(t, rest) for t in targets]
            elif spec == alias:
                return [t for t in targets]
        return None

    def _js(self, src: FileInfo, spec: str) -> str | None:
        aliased = None if spec.startswith(".") else self.ts_alias(spec)
        if aliased is not None:
            for base in aliased:
                hit = self._js_try(base.rstrip("/"))
                if hit:
                    return hit
            return None
        if spec.startswith("."):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(src.path), spec))
        elif spec.startswith(("@/", "~/")):
            base = spec[2:]
            for prefix in ("", "src/"):
                hit = self._js_try(prefix + base)
                if hit:
                    return hit
            return None
        else:
            return None
        return self._js_try(base)

    def _js_try(self, base: str) -> str | None:
        if base in self.by_path:
            return base
        if base.endswith((".js", ".jsx", ".mjs")):  # TS projects import "./x.js" for "./x.ts"
            no_ext = base.rsplit(".", 1)[0]
            for ext in (".ts", ".tsx", ".mts"):
                if no_ext + ext in self.by_path:
                    return no_ext + ext
        for ext in JS_EXTS:
            if base + ext in self.by_path:
                return base + ext
        for ext in JS_EXTS:
            if f"{base}/index{ext}" in self.by_path:
                return f"{base}/index{ext}"
        return None

    # -- java ---------------------------------------------------------------------------------
    def _java(self, spec: str) -> list[str]:
        spec = spec.rstrip(";").strip()
        if spec.endswith(".*"):
            pkg = spec[:-2].replace(".", "/")
            return [p for d, ps in self.dirs.items() if d.endswith(pkg) for p in ps if p.endswith(".java")]
        parts = spec.split(".")
        # static imports reference members: try progressively shorter prefixes
        for end in range(len(parts), 0, -1):
            suffix = ".".join(parts[:end])
            hits = [path for fq, path in self.java_classes.items() if fq.endswith(suffix)]
            if len(hits) == 1:
                return hits
        return []

    # -- go -----------------------------------------------------------------------------------
    def _go(self, spec: str) -> list[str]:
        if self.go_module and spec.startswith(self.go_module):
            rel = spec[len(self.go_module) :].strip("/") or "."
            return [p for p in self.dirs.get(rel, []) if p.endswith(".go") and not p.endswith("_test.go")]
        return []

    # -- c# -----------------------------------------------------------------------------------
    def _csharp(self, src: FileInfo, spec: str) -> list[str]:
        return [p for p in self.namespaces.get(spec, []) if p != src.path]

    def resolve(self, src: FileInfo, spec: str) -> list[str]:
        lang = src.language
        if lang == "python":
            hit = self._python(src, spec)
            return [hit] if hit else []
        if lang in JS_LANGS:
            hit = self._js(src, spec)
            return [hit] if hit else []
        if lang == "java":
            return self._java(spec)
        if lang == "go":
            return self._go(spec)
        if lang == "csharp":
            return self._csharp(src, spec)
        return []


def external_package_name(language: str | None, spec: str) -> str | None:
    """Top-level package name for an unresolved import (to link against manifests)."""
    if not spec or spec.startswith("."):
        return None
    if language == "python":
        return spec.split(".")[0]
    if language in JS_LANGS:
        if spec.startswith(("@/", "~/", "node:")):
            return None
        parts = spec.split("/")
        return "/".join(parts[:2]) if spec.startswith("@") else parts[0]
    if language == "go":
        return spec
    return None


def _norm_pkg(name: str) -> str:
    return name.lower().replace("_", "-")


def build_edges(
    files: list[FileInfo],
    symbols: list[SymbolInfo],
    package_names: set[str],
    go_module: str | None = None,
    ts_paths: list[tuple[str, list[str]]] | None = None,
) -> list[EdgeDraft]:
    resolver = ImportResolver(files, go_module, ts_paths)
    path_to_key = {f.path: f.key for f in files}
    pkg_lookup = {_norm_pkg(p): p for p in package_names}
    edges: set[EdgeDraft] = set()

    for f in files:
        for spec in f.imports:
            targets = resolver.resolve(f, spec)
            for t in targets:
                if t != f.path:
                    edges.add(EdgeDraft("imports", "file", f.key, "file", path_to_key[t], (("spec", spec),)))
            if not targets and not (f.language in JS_LANGS and resolver.ts_alias(spec) is not None):
                pkg = external_package_name(f.language, spec)
                if pkg:
                    hit = pkg_lookup.get(_norm_pkg(pkg))
                    if hit is None and f.language == "go":
                        hit = next((p for p in package_names if spec.startswith(p)), None)
                    if hit:
                        edges.add(EdgeDraft("depends_on", "file", f.key, "package", hit, (("spec", spec),)))

    # symbol-level edges: inheritance and calls, resolved by name
    by_name: dict[str, list[SymbolInfo]] = defaultdict(list)
    for s in symbols:
        by_name[s.name].append(s)
    file_imports: dict[int, set[int]] = defaultdict(set)
    for e in edges:
        if e.edge_type == "imports" and isinstance(e.dst_key, int):
            file_imports[e.src_key].add(e.dst_key)

    def pick(name: str, src: SymbolInfo, kinds: set[str] | None) -> SymbolInfo | None:
        short = name.split(".")[-1]
        cands = [c for c in by_name.get(short, []) if c.key != src.key and (kinds is None or c.kind in kinds)]
        if not cands:
            return None
        if len(cands) == 1:
            return cands[0]
        # prefer same file, then files the source file imports
        same = [c for c in cands if c.file_key == src.file_key]
        if len(same) == 1:
            return same[0]
        imported = [c for c in cands if c.file_key in file_imports[src.file_key]]
        if len(imported) == 1:
            return imported[0]
        return None

    type_kinds = {"class", "interface", "struct", "trait", "record", "enum", "type"}
    callable_kinds = {"function", "method", "class", "struct", "record"}
    for s in symbols:
        for b in s.bases:
            base = pick(b, s, type_kinds)
            if base:
                edges.add(EdgeDraft("inherits", "symbol", s.key, "symbol", base.key))
        for c in s.calls:
            callee = pick(c, s, callable_kinds)
            if callee:
                edges.add(EdgeDraft("calls", "symbol", s.key, "symbol", callee.key))
    return sorted(edges, key=lambda e: (e.edge_type, e.src_key, str(e.dst_key)))
