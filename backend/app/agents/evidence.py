"""Evidence collected by agent tools.

Every piece of tool output the model may rely on is registered as a numbered `Evidence` item and
shown to the model as `[n] label <source id="n">…</source>`, the same format `rag_baseline` uses
for retrieved chunks. The final answer cites `[n]`, so the same citation validator works for both
pipelines and the UI can render agent evidence with the existing source list.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Evidence:
    id: int
    tool: str
    title: str
    content: str
    path: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    symbol: str | None = None
    language: str | None = None

    @property
    def label(self) -> str:
        loc = self.path or f"({self.tool})"
        if self.path and self.start_line:
            loc += f":{self.start_line}-{self.end_line or self.start_line}"
        tool = f" ({self.tool})" if self.path else ""
        return f"[{self.id}] {loc}" + (f" · {self.symbol}" if self.symbol else "") + tool

    def block(self, max_chars: int | None = None) -> str:
        body = self.content
        if max_chars is not None and len(body) > max_chars:
            body = body[:max_chars] + "\n… (truncated)"
        return f'{self.label}\n<source id="{self.id}">\n{body}\n</source>'

    def to_source(self) -> dict[str, Any]:
        """Shape of `SourceOut`, so the chat UI renders agent evidence like retrieved chunks."""
        return {
            "chunk_id": self.id,
            "path": self.path or f"({self.tool})",
            "language": self.language,
            "chunk_type": f"tool:{self.tool}",
            "start_line": self.start_line or 0,
            "end_line": self.end_line or self.start_line or 0,
            "header": self.title,
            "content": self.content,
            "symbol": self.symbol,
            "score": 0.0,
            "signals": {},
        }


@dataclass
class EvidenceStore:
    items: list[Evidence] = field(default_factory=list)
    _by_key: dict[tuple[Any, ...], int] = field(default_factory=dict)

    def add(
        self,
        tool: str,
        title: str,
        content: str,
        *,
        path: str | None = None,
        start_line: int | None = None,
        end_line: int | None = None,
        symbol: str | None = None,
        language: str | None = None,
    ) -> tuple[Evidence, bool]:
        """Register evidence; returns (item, is_new). The same location is registered once, so a
        chunk found twice keeps one number and is not pasted into the context again."""
        key = (path, start_line, end_line) if path and start_line else (tool, title, content[:200])
        if key in self._by_key:
            return self.items[self._by_key[key] - 1], False
        ev = Evidence(len(self.items) + 1, tool, title, content, path, start_line, end_line, symbol, language)
        self.items.append(ev)
        self._by_key[key] = ev.id
        return ev, True

    def __len__(self) -> int:
        return len(self.items)

    @property
    def text(self) -> str:
        return "\n".join(e.content for e in self.items)
