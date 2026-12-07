"""Tree-sitter based extraction of symbols, imports, inheritance and calls.

A small per-language table maps node types onto symbol kinds. The walk is the same for every
language, so adding a language usually means adding one `LangSpec` entry.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

log = logging.getLogger(__name__)


@dataclass
class ParsedSymbol:
    kind: str
    name: str
    qualified_name: str
    start_line: int  # 1-based, inclusive
    end_line: int
    signature: str
    docstring: str | None = None
    bases: list[str] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    children: list[ParsedSymbol] = field(default_factory=list)

    @property
    def is_container(self) -> bool:
        return self.kind in CONTAINER_KINDS


@dataclass
class ParseResult:
    symbols: list[ParsedSymbol]  # top-level symbols (children nested)
    imports: list[str]
    namespace: str | None = None
    error: bool = False

    def walk(self) -> list[tuple[ParsedSymbol, ParsedSymbol | None]]:
        out: list[tuple[ParsedSymbol, ParsedSymbol | None]] = []

        def rec(sym: ParsedSymbol, parent: ParsedSymbol | None) -> None:
            out.append((sym, parent))
            for c in sym.children:
                rec(c, sym)

        for s in self.symbols:
            rec(s, None)
        return out


CONTAINER_KINDS = {"class", "interface", "struct", "enum", "trait", "record", "impl", "module"}


@dataclass(frozen=True)
class LangSpec:
    ts_name: str
    symbols: dict[str, str]  # node type -> kind
    imports: tuple[str, ...]
    calls: dict[str, str]  # call node type -> field holding the callee
    namespace: tuple[str, ...] = ()


_JS_SYMBOLS = {
    "class_declaration": "class",
    "abstract_class_declaration": "class",
    "function_declaration": "function",
    "generator_function_declaration": "function",
    "method_definition": "method",
    "interface_declaration": "interface",
    "type_alias_declaration": "type",
    "enum_declaration": "enum",
}

SPECS: dict[str, LangSpec] = {
    "python": LangSpec(
        "python",
        {"class_definition": "class", "function_definition": "function"},
        ("import_statement", "import_from_statement"),
        {"call": "function"},
    ),
    "javascript": LangSpec("javascript", _JS_SYMBOLS, ("import_statement",), {"call_expression": "function"}),
    "typescript": LangSpec("typescript", _JS_SYMBOLS, ("import_statement",), {"call_expression": "function"}),
    "tsx": LangSpec("tsx", _JS_SYMBOLS, ("import_statement",), {"call_expression": "function"}),
    "java": LangSpec(
        "java",
        {
            "class_declaration": "class",
            "interface_declaration": "interface",
            "enum_declaration": "enum",
            "record_declaration": "record",
            "annotation_type_declaration": "interface",
            "method_declaration": "method",
            "constructor_declaration": "method",
        },
        ("import_declaration",),
        {"method_invocation": "name", "object_creation_expression": "type"},
        ("package_declaration",),
    ),
    "go": LangSpec(
        "go",
        {"function_declaration": "function", "method_declaration": "method", "type_spec": "type"},
        ("import_spec",),
        {"call_expression": "function"},
        ("package_clause",),
    ),
    "csharp": LangSpec(
        "csharp",
        {
            "class_declaration": "class",
            "interface_declaration": "interface",
            "struct_declaration": "struct",
            "enum_declaration": "enum",
            "record_declaration": "record",
            "method_declaration": "method",
            "constructor_declaration": "method",
        },
        ("using_directive",),
        {"invocation_expression": "function", "object_creation_expression": "type"},
        ("namespace_declaration", "file_scoped_namespace_declaration"),
    ),
    "rust": LangSpec(
        "rust",
        {
            "struct_item": "struct",
            "enum_item": "enum",
            "trait_item": "trait",
            "impl_item": "impl",
            "function_item": "function",
            "mod_item": "module",
        },
        ("use_declaration",),
        {"call_expression": "function"},
    ),
}


def supported(language: str | None) -> bool:
    return language in SPECS


@lru_cache(maxsize=16)
def _parser(ts_name: str) -> Any:
    from tree_sitter_language_pack import get_parser

    return get_parser(ts_name)  # type: ignore[arg-type]


def _text(node: Any, src: bytes) -> str:
    return src[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _first_line(text: str, limit: int = 300) -> str:
    line = text.strip().splitlines()[0] if text.strip() else ""
    return line[:limit]


_IDENT_TYPES = {
    "identifier",
    "type_identifier",
    "property_identifier",
    "field_identifier",
    "constant",
}


def _name_of(node: Any, src: bytes) -> str | None:
    n = node.child_by_field_name("name")
    if n is not None:
        return _text(n, src)
    if node.type == "impl_item":  # rust: impl Trait for Type
        t = node.child_by_field_name("type")
        return _text(t, src) if t is not None else None
    for c in node.children:
        if c.type in _IDENT_TYPES:
            return _text(c, src)
    return None


def _signature(node: Any, src: bytes, language: str) -> str:
    """Declaration text up to the start of the body."""
    body = node.child_by_field_name("body")
    end = body.start_byte if body is not None else node.end_byte
    sig = src[node.start_byte : end].decode("utf-8", errors="replace").strip()
    sig = re.sub(r"\s+", " ", sig)
    if language == "python":
        sig = sig.rstrip(":")
    return sig[:500]


def _python_docstring(node: Any, src: bytes) -> str | None:
    body = node.child_by_field_name("body")
    if body is None or not body.children:
        return None
    first = body.children[0]
    doc_node = None
    if first.type in ("docstring", "string"):  # newer grammars emit a `docstring` node
        doc_node = first
    elif first.type == "expression_statement" and first.children and first.children[0].type == "string":
        doc_node = first.children[0]
    if doc_node is None:
        return None
    content = [c for c in doc_node.children if c.type == "string_content"]
    raw = "".join(_text(c, src) for c in content) if content else _text(doc_node, src).strip("\"' ")
    return raw.strip()[:2000] or None


def _leading_comment(node: Any, src: bytes) -> str | None:
    """JSDoc / Javadoc / XML doc comment immediately preceding the declaration."""
    prev = node.prev_named_sibling
    target = node
    # exported declarations: comment sits before the export statement
    if prev is None and node.parent is not None and node.parent.type in ("export_statement",):
        target = node.parent
        prev = target.prev_named_sibling
    if prev is None or prev.type not in ("comment", "line_comment", "block_comment"):
        return None
    if target.start_point[0] - prev.end_point[0] > 1:
        return None
    text = _text(prev, src)
    text = re.sub(r"\s*\*/\s*$", "", text)
    text = re.sub(r"^\s*(/\*\*?|\*|///?)\s?", "", text, flags=re.M)
    return text.strip()[:2000] or None


def _bases(node: Any, src: bytes, language: str) -> list[str]:
    names: list[str] = []
    if language == "python":
        sc = node.child_by_field_name("superclasses")
        if sc is not None:
            names = [_text(c, src) for c in sc.named_children if c.type != "keyword_argument"]
    elif language in ("javascript", "typescript", "tsx"):
        for c in node.children:
            if c.type == "class_heritage":
                for clause in c.named_children:
                    if clause.type in ("extends_clause", "implements_clause"):
                        names += [_text(x, src) for x in clause.named_children]
                    else:  # plain JS: class_heritage -> expression
                        names.append(_text(clause, src))
            elif c.type == "extends_type_clause":  # interface X extends Y
                names += [_text(x, src) for x in c.named_children]
    elif language == "java":
        for fname in ("superclass", "interfaces"):
            f = node.child_by_field_name(fname)
            if f is not None:
                names += re.findall(
                    r"[A-Za-z_][\w.]*(?:<[^>]*>)?",
                    _text(f, src).replace("extends", "").replace("implements", ""),
                )
        for c in node.children:
            if c.type == "extends_interfaces":
                names += re.findall(r"[A-Za-z_][\w.]*", _text(c, src).replace("extends", ""))
    elif language == "csharp":
        for c in node.children:
            if c.type == "base_list":
                names += [_text(x, src) for x in c.named_children]
    elif language == "rust" and node.type == "impl_item":
        t = node.child_by_field_name("trait")
        if t is not None:
            names.append(_text(t, src))
    cleaned = []
    for n in names:
        n = re.sub(r"<.*>", "", n).strip()
        if n and n not in cleaned:
            cleaned.append(n)
    return cleaned


def _callee_name(node: Any, src: bytes, fieldname: str) -> str | None:
    f = node.child_by_field_name(fieldname)
    if f is None:
        return None
    text = _text(f, src)
    # obj.method(...) / pkg.Func(...) / this.x.y() -> last segment
    text = re.split(r"[.:>]", text)[-1]
    text = re.sub(r"<.*", "", text).strip()
    if not re.fullmatch(r"[A-Za-z_]\w*", text):
        return None
    return text


def _collect_calls(node: Any, src: bytes, spec: LangSpec, out: set[str], stop_types: set[str]) -> None:
    stack = list(node.children)
    while stack:
        n = stack.pop()
        if n.type in stop_types:
            continue  # nested symbol: its calls belong to it
        if n.type in spec.calls:
            name = _callee_name(n, src, spec.calls[n.type])
            if name:
                out.add(name)
        stack.extend(n.children)


def _import_spec(node: Any, src: bytes, language: str) -> list[str]:
    text = _text(node, src)
    if language == "python":
        if node.type == "import_from_statement":
            mod = node.child_by_field_name("module_name")
            base = _text(mod, src) if mod is not None else ""
            names = [_text(c, src).split(" as ")[0] for c in node.children_by_field_name("name")]
            # "from . import x" -> ".x"; "from pkg import mod" keeps module and member candidates
            if base.strip(".") == "" and names:
                return [base + n for n in names]
            return [base] + [f"{base}.{n}" if not base.endswith(".") else base + n for n in names]
        return [
            _text(c, src).split(" as ")[0].strip()
            for c in node.named_children
            if c.type in ("dotted_name", "aliased_import")
        ]
    if language in ("javascript", "typescript", "tsx"):
        s = node.child_by_field_name("source")
        return [_text(s, src).strip("'\"`")] if s is not None else []
    if language == "java":
        return [re.sub(r"^import\s+(static\s+)?|;$", "", text).strip()]
    if language == "go":
        p = node.child_by_field_name("path")
        return [_text(p, src).strip('"`')] if p is not None else []
    if language == "csharp":
        return [re.sub(r"^(global\s+)?using\s+(static\s+)?|;$", "", text).split("=")[-1].strip()]
    if language == "rust":
        return [re.sub(r"^(pub\s+)?use\s+|;$", "", text).strip()]
    return []


def _js_arrow_symbol(node: Any, src: bytes) -> tuple[str, Any] | None:
    """`const foo = (...) => {...}` / `const foo = function() {}` -> function symbol."""
    if node.type not in ("variable_declarator", "public_field_definition", "field_definition"):
        return None
    value = node.child_by_field_name("value")
    if value is None or value.type not in ("arrow_function", "function_expression", "function"):
        return None
    name = node.child_by_field_name("name") or node.child_by_field_name("property")
    if name is None:
        name = next((c for c in node.children if c.type in _IDENT_TYPES), None)
    return (_text(name, src), value) if name is not None else None


def parse_source(text: str, language: str | None) -> ParseResult:
    if language not in SPECS:
        return ParseResult([], [])
    spec = SPECS[language]
    src = text.encode("utf-8")
    try:
        tree = _parser(spec.ts_name).parse(src)
    except Exception as e:  # noqa: BLE001
        log.warning("tree-sitter failed for %s: %s", language, e)
        return ParseResult([], [], error=True)

    root = tree.root_node
    imports: list[str] = []
    namespace: str | None = None
    top: list[ParsedSymbol] = []
    symbol_types = set(spec.symbols)
    js_like = language in ("javascript", "typescript", "tsx")

    def visit(node: Any, parent: ParsedSymbol | None, qual_prefix: str) -> None:
        nonlocal namespace
        for child in node.children:
            t = child.type
            if t in spec.imports:
                imports.extend(i for i in _import_spec(child, src, language) if i)
                continue
            if t in spec.namespace and namespace is None:
                n = child.child_by_field_name("name")
                namespace = _text(n, src) if n is not None else _text(child, src).split()[-1].rstrip(";{")
            if js_like and t == "call_expression":  # require('x')
                fn = child.child_by_field_name("function")
                if fn is not None and _text(fn, src) == "require":
                    m = re.search(r"['\"`]([^'\"`]+)['\"`]", _text(child, src))
                    if m:
                        imports.append(m.group(1))

            kind = spec.symbols.get(t)
            body_node = child
            name: str | None = None
            if kind is None and js_like:
                arrow = _js_arrow_symbol(child, src)
                if arrow is not None:
                    name, body_node = arrow
                    kind = "method" if parent is not None and parent.is_container else "function"
            if kind is not None:
                name = name or _name_of(child, src)
                if not name:
                    visit(child, parent, qual_prefix)
                    continue
                if kind == "function" and parent is not None and parent.is_container:
                    kind = "method"
                if language == "go" and t == "type_spec":
                    tnode = child.child_by_field_name("type")
                    if tnode is not None and tnode.type == "struct_type":
                        kind = "struct"
                    elif tnode is not None and tnode.type == "interface_type":
                        kind = "interface"
                if language == "go" and t == "method_declaration":
                    recv = child.child_by_field_name("receiver")
                    if recv is not None:
                        m = re.search(r"\*?\s*([A-Za-z_]\w*)\s*\)", _text(recv, src))
                        if m:
                            qual_prefix = f"{m.group(1)}."
                qualified = f"{qual_prefix}{name}"
                doc = _python_docstring(child, src) if language == "python" else _leading_comment(child, src)
                sym = ParsedSymbol(
                    kind=kind,
                    name=name,
                    qualified_name=qualified,
                    start_line=child.start_point[0] + 1,
                    end_line=child.end_point[0] + 1,
                    signature=_signature(child, src, language)
                    if child is body_node
                    else _first_line(_text(child, src)),
                    docstring=doc,
                    bases=_bases(child, src, language) if kind in CONTAINER_KINDS else [],
                )
                # include decorators (python) in the symbol span
                if child.parent is not None and child.parent.type == "decorated_definition":
                    sym.start_line = child.parent.start_point[0] + 1
                calls: set[str] = set()
                if not sym.is_container:
                    _collect_calls(body_node, src, spec, calls, symbol_types)
                sym.calls = sorted(calls)
                (parent.children if parent is not None else top).append(sym)
                visit(body_node, sym, f"{qualified}.")
                if language == "go" and t == "method_declaration":
                    qual_prefix = ""  # reset receiver prefix for siblings
            else:
                visit(child, parent, qual_prefix)

    visit(root, None, "")
    uniq_imports = list(dict.fromkeys(imports))  # dedupe, keeping first-seen order
    return ParseResult(top, uniq_imports, namespace=namespace, error=root.has_error and not top)
