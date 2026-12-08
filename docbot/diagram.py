"""Module dependency diagram and import cycles, drawn from the code graph and not by the model."""

from __future__ import annotations

from collections.abc import Callable

from .graph import CodeGraph
from .scanner import ROOT_MODULE

MAX_DIAGRAM_EDGES = 60
MAX_CYCLES = 10


def module_dependencies(graph: CodeGraph, module_of: Callable[[str], str]) -> dict[str, set[str]]:
    """Module -> other modules it imports from. Imports inside one module are left out."""
    deps: dict[str, set[str]] = {}
    for path, targets in graph.file_dependencies().items():
        src = module_of(path)
        deps.setdefault(src, set())
        for t in targets:
            dst = module_of(t)
            deps.setdefault(dst, set())
            if dst != src:
                deps[src].add(dst)
    return deps


def cycles(deps: dict[str, set[str]]) -> list[list[str]]:
    """Groups of nodes that import each other, directly or through others.

    Each group is a strongly connected component with more than one member, sorted, and the
    groups are sorted too, so the output does not depend on scan order.
    """
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    found: list[list[str]] = []
    counter = 0
    for root in sorted(deps):
        if root in index:
            continue
        # Iterative Tarjan, so a long import chain cannot hit the recursion limit.
        work = [(root, iter(sorted(deps[root])))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, children = work[-1]
            advanced = False
            for child in children:
                if child not in index:
                    index[child] = low[child] = counter
                    counter += 1
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(sorted(deps.get(child, ())))))
                    advanced = True
                    break
                if child in on_stack:
                    low[node] = min(low[node], index[child])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                group = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    group.append(member)
                    if member == node:
                        break
                if len(group) > 1:
                    found.append(sorted(group))
    return sorted(found)


def _cycle_path(group: list[str], deps: dict[str, set[str]]) -> list[str]:
    """One concrete loop through the group, starting at its first member: a -> b -> a."""
    members = set(group)
    start = group[0]
    seen = {start}
    path = [start]

    def walk(node: str) -> bool:
        for nxt in sorted(deps.get(node, ()) & members):
            if nxt == start:
                path.append(start)
                return True
            if nxt not in seen:
                seen.add(nxt)
                path.append(nxt)
                if walk(nxt):
                    return True
                path.pop()
        return False

    walk(start)
    return path


def _label(name: str) -> str:
    return "Top-level files" if name == ROOT_MODULE else name


def _code(text: str) -> str:
    return "`" + text.replace("`", "'") + "`"


def architecture_section(
    graph: CodeGraph, module_of: Callable[[str], str], mermaid: bool = False
) -> str:
    """Markdown for the end of the overview page, or "" when no module imports another.

    `mermaid` adds a diagram block; Confluence has no native renderer for one, so it is only
    used for Markdown output. The table and the cycle list are always included.
    """
    deps = module_dependencies(graph, module_of)
    edges = sorted((a, b) for a, targets in deps.items() for b in targets)
    file_loops = cycles(graph.file_dependencies())
    if not edges and not file_loops:
        return ""
    lines = [
        "## Module dependencies",
        "",
        "Drawn from the code's import statements, not written by the model.",
        "",
    ]
    if edges:
        if mermaid:
            if len(edges) <= MAX_DIAGRAM_EDGES:
                ids = {n: f"n{i}" for i, n in enumerate(sorted(deps))}
                lines += ["```mermaid", "graph LR"]
                for a, b in edges:
                    lines.append(
                        f'  {ids[a]}["{_label(a).replace(chr(34), "")}"] --> '
                        f'{ids[b]}["{_label(b).replace(chr(34), "")}"]'
                    )
                lines += ["```", ""]
            else:
                lines += [f"The diagram is left out: {len(edges)} dependencies is too many.", ""]
        used_by: dict[str, list[str]] = {}
        for a, b in edges:
            used_by.setdefault(b, []).append(a)
        lines += ["| Module | Imports from | Imported by |", "| --- | --- | --- |"]
        for name in sorted(deps):
            out = ", ".join(_code(_label(d)) for d in sorted(deps[name])) or "-"
            into = ", ".join(_code(_label(d)) for d in sorted(used_by.get(name, []))) or "-"
            lines.append(f"| {_code(_label(name))} | {out} | {into} |")
        lines.append("")
    module_loops = cycles(deps)
    lines.append("### Import cycles")
    lines.append("")
    if not module_loops and not file_loops:
        lines += ["No import cycles found.", ""]
    for title, groups, graph_deps, name in (
        ("Between modules", module_loops, deps, _label),
        ("Between files", file_loops, graph.file_dependencies(), str),
    ):
        if not groups:
            continue
        lines.append(f"{title}:")
        lines.append("")
        for group in groups[:MAX_CYCLES]:
            path = _cycle_path(group, graph_deps)
            lines.append("- " + " → ".join(_code(name(n)) for n in path))
        if len(groups) > MAX_CYCLES:
            lines.append(f"- and {len(groups) - MAX_CYCLES} more")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
