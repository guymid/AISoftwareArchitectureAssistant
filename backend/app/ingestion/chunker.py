"""Chunking strategy.

* Code: one chunk per top-level function. A class that fits the size budget becomes a single
  chunk. A larger class becomes a header chunk (signature, docstring, member signatures) plus
  one chunk per member. Module-level code outside any symbol (imports, constants, scripts) is
  grouped into "module" chunks. Oversized pieces are split into overlapping line windows.
* Markdown: sections by heading, small sections merged, with the heading breadcrumb kept.
* Anything else: whole file if small, otherwise overlapping line windows.

Every chunk carries a `header` ("path :: Qualified.name (kind)") that is prepended at embedding
time, which gives the embedding model the context it needs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.ingestion.parser import ParsedSymbol, ParseResult

WINDOW_LINES = 80
WINDOW_OVERLAP = 12
MIN_MODULE_CHUNK_LINES = 3


@dataclass
class ChunkDraft:
    chunk_type: str
    start_line: int  # 1-based inclusive
    end_line: int
    header: str
    content: str
    symbol: ParsedSymbol | None = None

    @property
    def token_estimate(self) -> int:
        return max(1, len(self.content) // 4)


def _slice(lines: list[str], start: int, end: int) -> str:
    return "\n".join(lines[start - 1 : end])


def _windows(lines: list[str], start: int, end: int, max_chars: int) -> list[tuple[int, int]]:
    """Split [start, end] into windows bounded by line count and character budget.

    A window shrinks by halving until it fits or is a single line; one line longer than the budget
    (minified code, long HTML lines) becomes a window on its own. Halving must be able to reach a
    single line: stopping at two lines that are still over budget would never terminate.
    """
    out: list[tuple[int, int]] = []
    s = start
    while s <= end:
        e = min(end, s + WINDOW_LINES - 1)
        while e > s and len(_slice(lines, s, e)) > max_chars:
            e = s + (e - s) // 2
        out.append((s, e))
        if e >= end:
            break
        s = max(s + 1, e - WINDOW_OVERLAP + 1)
    return out


def _ranges(start: int, end: int, covered: set[int]) -> list[tuple[int, int]]:
    """Maximal runs of lines in [start, end] that are not in `covered`."""
    out: list[tuple[int, int]] = []
    i = start
    while i <= end:
        if i in covered:
            i += 1
            continue
        j = i
        while j + 1 <= end and j + 1 not in covered:
            j += 1
        out.append((i, j))
        i = j + 1
    return out


def _meaningful(segment: str) -> bool:
    """At least a few lines that are not blank, comments or lone brackets."""
    lines = [
        ln.strip()
        for ln in segment.splitlines()
        if ln.strip() and not ln.strip().startswith(("#", "//")) and ln.strip() not in ("}", "};", ")", "]")
    ]
    return len(lines) >= MIN_MODULE_CHUNK_LINES


def _sym_header(path: str, sym: ParsedSymbol) -> str:
    return f"{path} :: {sym.qualified_name} ({sym.kind})"


def _emit_symbol(
    path: str, lines: list[str], sym: ParsedSymbol, max_chars: int, out: list[ChunkDraft]
) -> None:
    body = _slice(lines, sym.start_line, sym.end_line)
    if len(body) <= max_chars:
        out.append(ChunkDraft("code", sym.start_line, sym.end_line, _sym_header(path, sym), body, sym))
        return
    if sym.is_container and sym.children:
        # outline chunk: declaration + docstring + member signatures
        first_child = min(c.start_line for c in sym.children)
        decl_end = max(sym.start_line, first_child - 1)
        preamble = _slice(lines, sym.start_line, decl_end)
        preamble_fits = len(preamble) <= max_chars // 2
        if not preamble_fits:
            preamble = preamble[: max_chars // 2]
        members = "\n".join(f"    {c.signature}" for c in sym.children)
        header_body = f"{preamble}\n    # members:\n{members}"[:max_chars]
        out.append(
            ChunkDraft(
                "code", sym.start_line, decl_end, _sym_header(path, sym) + " [outline]", header_body, sym
            )
        )
        for child in sym.children:
            _emit_symbol(path, lines, child, max_chars, out)
        # class body outside any member (fields, constants, config): without this, a large
        # field-heavy class (settings, schemas, ORM models) would be mostly unindexed
        covered: set[int] = set()
        for c in sym.children:
            covered.update(range(c.start_line, c.end_line + 1))
        for s, e in _ranges(sym.start_line, sym.end_line, covered):
            if s == sym.start_line and preamble_fits:
                continue  # already whole in the outline
            if not _meaningful(_slice(lines, s, e)):
                continue
            for ws, we in _windows(lines, s, e, max_chars):
                out.append(
                    ChunkDraft("code", ws, we, f"{_sym_header(path, sym)} [body]", _slice(lines, ws, we), sym)
                )
        return
    for i, (s, e) in enumerate(_windows(lines, sym.start_line, sym.end_line, max_chars)):
        out.append(
            ChunkDraft("code", s, e, f"{_sym_header(path, sym)} [part {i + 1}]", _slice(lines, s, e), sym)
        )


def chunk_code(path: str, text: str, parsed: ParseResult, max_chars: int) -> list[ChunkDraft]:
    lines = text.splitlines()
    n = len(lines)
    if not parsed.symbols:
        return chunk_plain(path, text, "code", max_chars)

    out: list[ChunkDraft] = []
    covered = [False] * (n + 2)
    for sym in parsed.symbols:
        _emit_symbol(path, lines, sym, max_chars, out)
        for i in range(sym.start_line, min(sym.end_line, n) + 1):
            covered[i] = True

    # module-level code not inside any top-level symbol
    for i, j in _ranges(1, n, {k for k in range(1, n + 1) if covered[k]}):
        if _meaningful(_slice(lines, i, j)):
            for s, e in _windows(lines, i, j, max_chars):
                out.append(ChunkDraft("code", s, e, f"{path} :: <module>", _slice(lines, s, e)))

    out.sort(key=lambda c: (c.start_line, c.end_line))
    return out


_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")


def chunk_markdown(path: str, text: str, max_chars: int) -> list[ChunkDraft]:
    lines = text.splitlines()
    sections: list[tuple[int, int, str]] = []  # start, end, breadcrumb
    crumbs: list[str] = []
    start = 1
    current = ""
    in_fence = False
    for idx, line in enumerate(lines, start=1):
        if line.strip().startswith("```"):
            in_fence = not in_fence
        m = None if in_fence else _HEADING.match(line)
        if m and idx > start:
            sections.append((start, idx - 1, current))
            start = idx
        if m:
            level = len(m.group(1))
            crumbs = crumbs[: level - 1] + [m.group(2).strip()]
            current = " > ".join(crumbs)
    sections.append((start, len(lines), current))

    # merge tiny sections into the following one
    merged: list[tuple[int, int, str]] = []
    for s, e, crumb in sections:
        if merged and len(_slice(lines, merged[-1][0], merged[-1][1])) < 400:
            ps, _, pc = merged.pop()
            merged.append((ps, e, pc or crumb))
        else:
            merged.append((s, e, crumb))

    out: list[ChunkDraft] = []
    for s, e, crumb in merged:
        if not _slice(lines, s, e).strip():
            continue
        header = f"{path} :: {crumb}" if crumb else path
        for ws, we in _windows(lines, s, e, max_chars):
            out.append(ChunkDraft("doc", ws, we, header, _slice(lines, ws, we)))
    return out


def chunk_plain(path: str, text: str, chunk_type: str, max_chars: int) -> list[ChunkDraft]:
    lines = text.splitlines()
    if not lines or not text.strip():
        return []
    if len(text) <= max_chars and len(lines) <= WINDOW_LINES * 2:
        return [ChunkDraft(chunk_type, 1, len(lines), path, text)]
    return [
        ChunkDraft(chunk_type, s, e, f"{path} [lines {s}-{e}]", _slice(lines, s, e))
        for s, e in _windows(lines, 1, len(lines), max_chars)
    ]


def chunk_file(
    path: str, text: str, language: str | None, kind: str, parsed: ParseResult | None, max_chars: int
) -> list[ChunkDraft]:
    if language == "markdown":
        return chunk_markdown(path, text, max_chars)
    if kind == "code" and parsed is not None:
        return chunk_code(path, text, parsed, max_chars)
    return chunk_plain(path, text, kind if kind in ("doc", "config", "code") else "other", max_chars)


# -------------------------------------------------------------------------------------------
# Code-aware keyword tokens
# -------------------------------------------------------------------------------------------

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")


def split_identifier(ident: str) -> list[str]:
    parts: list[str] = []
    for piece in ident.split("_"):
        parts.extend(_CAMEL.findall(piece))
    return [p.lower() for p in parts if len(p) > 1]


def code_search_text(header: str, content: str) -> str:
    """Original text plus split identifiers, so `getUserById` matches a search for "user id"."""
    extra: list[str] = []
    seen: set[str] = set()
    for ident in _IDENT.findall(header + "\n" + content):
        if ident in seen:
            continue
        seen.add(ident)
        parts = split_identifier(ident)
        if len(parts) > 1:
            extra.append(" ".join(parts))
    return f"{header}\n{content}\n{' '.join(extra)}"
