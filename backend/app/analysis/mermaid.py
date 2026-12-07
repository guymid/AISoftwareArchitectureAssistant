"""Mermaid diagrams: C4 (context, container, component) and the module dependency flowchart.

The LLM never writes Mermaid. It returns a *structure* (people, systems, containers, relations),
which is validated (ids unique, relation endpoints known), and this module renders the syntax, so
a diagram cannot contain injected text or broken syntax. `validate()` re-checks the rendered code
(identifiers, quoting, braces, declared relation endpoints) before anything is stored or shown;
the frontend additionally runs `mermaid.parse()` before rendering.
"""

from __future__ import annotations

import re
from typing import Any

_ID = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DECL = re.compile(
    r"^\s*(Person|Person_Ext|System|System_Ext|SystemDb|SystemDb_Ext|Container|ContainerDb|Container_Ext|"
    r"Component|ComponentDb|System_Boundary|Container_Boundary|Boundary|Enterprise_Boundary)\(\s*([^,\s)]+)"
)
_REL = re.compile(
    r"^\s*(?:Rel|BiRel|Rel_[UDLR]|Rel_(?:Up|Down|Left|Right|Back))\(\s*([^,\s]+)\s*,\s*([^,\s]+)"
)
_FLOW_NODE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\[")
_FLOW_EDGE = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*-+.*?>\s*(?:\|[^|]*\|\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*$"
)


def text(s: Any, limit: int = 80) -> str:
    """A label safe inside a double-quoted Mermaid string: no quotes, newlines, braces or backticks."""
    t = re.sub(r"[\"`{}<>\[\]();#\\]", " ", str(s or ""))
    t = " ".join(t.split())
    return t[: limit - 1] + "…" if len(t) > limit else t


def ident(raw: Any, used: set[str] | None = None) -> str:
    base = re.sub(r"[^A-Za-z0-9_]", "_", str(raw or "x")).strip("_") or "x"
    if not base[0].isalpha():
        base = "n_" + base
    base = base[:40]
    out, i = base, 2
    while used is not None and out in used:
        out, i = f"{base}_{i}", i + 1
    if used is not None:
        used.add(out)
    return out


def validate(code: str) -> list[str]:
    """Structural checks on generated Mermaid. Returns problems (empty = valid)."""
    problems: list[str] = []
    lines = [ln for ln in code.splitlines() if ln.strip() and not ln.strip().startswith("%%")]
    if not lines:
        return ["empty diagram"]
    head = lines[0].strip()
    declared: set[str] = set()
    depth = 0
    is_c4 = head.startswith("C4")
    if not (is_c4 or head.startswith(("flowchart", "graph"))):
        problems.append(f"unknown diagram type: {head[:30]}")
    for n, ln in enumerate(lines[1:], 2):
        if ln.count('"') % 2:
            problems.append(f"line {n}: unbalanced quotes")
        depth += ln.count("{") - ln.count("}")
        if depth < 0:
            problems.append(f"line {n}: unmatched closing brace")
            depth = 0
        if is_c4:
            if m := _DECL.match(ln):
                ident_ = m.group(2)
                if not _ID.match(ident_):
                    problems.append(f"line {n}: invalid id {ident_!r}")
                if ident_ in declared:
                    problems.append(f"line {n}: duplicate id {ident_!r}")
                declared.add(ident_)
            elif m := _REL.match(ln):
                for end in (m.group(1), m.group(2)):
                    if end not in declared:
                        problems.append(f"line {n}: relation to undeclared {end!r}")
        else:
            if m := _FLOW_NODE.match(ln):
                declared.add(m.group(1))
            elif m := _FLOW_EDGE.match(ln):
                for end in (m.group(1), m.group(2)):
                    if end not in declared:
                        problems.append(f"line {n}: edge to undeclared {end!r}")
    if depth:
        problems.append("unbalanced braces")
    return problems


# ---------------------------------------------------------------------------------------- C4


def c4_context(model: dict[str, Any]) -> str:
    sys_ = model["system"]
    out = ["C4Context", f"title System context: {text(sys_['name'])}"]
    for p in model.get("people", []):
        out.append(f'Person({p["id"]}, "{text(p["name"])}", "{text(p.get("description"), 120)}")')
    out.append(f'System({sys_["id"]}, "{text(sys_["name"])}", "{text(sys_.get("description"), 120)}")')
    for e in model.get("external_systems", []):
        out.append(f'System_Ext({e["id"]}, "{text(e["name"])}", "{text(e.get("description"), 120)}")')
    known = {
        sys_["id"],
        *(p["id"] for p in model.get("people", [])),
        *(e["id"] for e in model.get("external_systems", [])),
    }
    container_ids = {c["id"] for c in model.get("containers", [])}
    seen: set[tuple[str, str]] = set()
    for r in model.get("relations", []):
        # containers collapse into the system at context level
        a = sys_["id"] if r["from"] in container_ids else r["from"]
        b = sys_["id"] if r["to"] in container_ids else r["to"]
        if a == b or a not in known or b not in known or (a, b) in seen:
            continue
        seen.add((a, b))
        out.append(f'Rel({a}, {b}, "{text(r.get("label") or "uses")}")')
    return "\n".join(out)


def c4_container(model: dict[str, Any]) -> str:
    sys_ = model["system"]
    out = ["C4Container", f"title Containers: {text(sys_['name'])}"]
    for p in model.get("people", []):
        out.append(f'Person({p["id"]}, "{text(p["name"])}", "{text(p.get("description"), 120)}")')
    out.append(f'System_Boundary({sys_["id"]}_b, "{text(sys_["name"])}") {{')
    for c in model.get("containers", []):
        kind = "ContainerDb" if c.get("database") else "Container"
        out.append(
            f'  {kind}({c["id"]}, "{text(c["name"])}", "{text(c.get("technology"), 60)}", '
            f'"{text(c.get("description"), 120)}")'
        )
    out.append("}")
    for e in model.get("external_systems", []):
        out.append(f'System_Ext({e["id"]}, "{text(e["name"])}", "{text(e.get("description"), 120)}")')
    for r in model.get("relations", []):
        if r["from"] == sys_["id"] or r["to"] == sys_["id"]:
            continue
        tech = f', "{text(r["technology"], 40)}"' if r.get("technology") else ""
        out.append(f'Rel({r["from"]}, {r["to"]}, "{text(r.get("label") or "uses")}"{tech})')
    return "\n".join(out)


def c4_component(
    container: dict[str, Any], components: list[dict[str, Any]], rels: list[dict[str, Any]]
) -> str:
    out = [
        "C4Component",
        f"title Components: {text(container['name'])}",
        f'Container_Boundary({container["id"]}_b, "{text(container["name"])}") {{',
    ]
    for c in components:
        out.append(
            f'  Component({c["id"]}, "{text(c["name"])}", "{text(c.get("technology"), 40)}", '
            f'"{text(c.get("description"), 120)}")'
        )
    out.append("}")
    for r in rels:
        out.append(f'Rel({r["from"]}, {r["to"]}, "{text(r["label"])}")')
    return "\n".join(out)


# ---------------------------------------------------------------------------------- flowchart


def module_flowchart(modules: list[dict[str, Any]], edges: list[dict[str, Any]], limit: int = 30) -> str:
    """Module dependency graph (largest modules by coupling); cycle edges drawn in red."""
    keep = [m["module"] for m in modules[:limit]]
    used: set[str] = set()
    ids = {m: ident("m_" + m, used) for m in keep}
    out = ["flowchart LR"]
    for m in keep:
        out.append(f'  {ids[m]}["{text(m, 60)}"]')
    red = []
    k = 0
    for e in edges:
        if e["src"] in ids and e["dst"] in ids:
            out.append(f"  {ids[e['src']]} -->|{int(e['imports'])}| {ids[e['dst']]}")
            if e.get("in_cycle"):
                red.append(k)
            k += 1
    if red:
        out.append(f"  linkStyle {','.join(map(str, red))} stroke:#d33,stroke-width:2px")
    return "\n".join(out)
