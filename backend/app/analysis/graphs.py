"""Graph algorithms for the dependency graph: strongly connected components and cycles.

Iterative Tarjan, so a long import chain cannot hit Python's recursion limit.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Hashable, Iterable, Mapping
from typing import TypeVar

N = TypeVar("N", bound=Hashable)


def tarjan_scc(nodes: Iterable[N], adj: Mapping[N, Iterable[N]]) -> list[list[N]]:
    """All strongly connected components (each a list of nodes), in reverse topological order."""
    index: dict[N, int] = {}
    low: dict[N, int] = {}
    on_stack: set[N] = set()
    stack: list[N] = []
    out: list[list[N]] = []
    counter = 0
    for root in nodes:
        if root in index:
            continue
        # each frame: (node, iterator over its successors)
        work = [(root, iter(adj.get(root, ())))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            v, it = work[-1]
            pushed = False
            for w in it:
                if w not in index:
                    index[w] = low[w] = counter
                    counter += 1
                    stack.append(w)
                    on_stack.add(w)
                    work.append((w, iter(adj.get(w, ()))))
                    pushed = True
                    break
                if w in on_stack:
                    low[v] = min(low[v], index[w])
            if pushed:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[v])
            if low[v] == index[v]:
                comp: list[N] = []
                while True:
                    w = stack.pop()
                    on_stack.discard(w)
                    comp.append(w)
                    if w == v:
                        break
                out.append(comp)
    return out


def cycles(nodes: Iterable[N], adj: Mapping[N, Iterable[N]]) -> list[list[N]]:
    """SCCs that contain a cycle (more than one node, or a self-loop), largest first."""
    found = [c for c in tarjan_scc(nodes, adj) if len(c) > 1 or c[0] in set(adj.get(c[0], ()))]
    return sorted((sorted(c, key=str) for c in found), key=lambda c: (-len(c), str(c[0])))


def example_cycle(members: list[N], adj: Mapping[N, Iterable[N]]) -> list[N]:
    """One concrete cycle inside an SCC, as a path [a, b, …, a] (shortest from its first node)."""
    inside = set(members)
    start = members[0]
    prev: dict[N, N] = {}
    q: deque[N] = deque([start])
    seen = {start}
    while q:
        v = q.popleft()
        for w in adj.get(v, ()):
            if w not in inside:
                continue
            if w == start:
                path = [v]
                while path[-1] != start:
                    path.append(prev[path[-1]])
                return [start, *reversed(path[:-1]), start]
            if w not in seen:
                seen.add(w)
                prev[w] = v
                q.append(w)
    return [start]
