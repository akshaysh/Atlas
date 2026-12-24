"""Render a :class:`RepoGraph` as Mermaid diagrams and as the Markdown report.

Every name, path and label comes from the analyzed repository and is therefore untrusted:
it is escaped for whichever format it is written into. The Mermaid sources carry no design
profile styling.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterable, Mapping
from pathlib import PurePosixPath

from atlas.analysis.models import RepoGraph
from atlas.blueprint.spec import FlowchartDiagram
from atlas.common.text import clean_text

_LAYERS = ("entrypoint", "controller", "service", "model", "storage", "other")
# What stands around the label of a node of a chart, by its kind.
_CHART_SHAPES = {"start": ("([", "])"), "end": ("([", "])"), "decision": ("{", "}")}
_CYCLE_STYLE = "fill:#fde2e2,stroke:#c0392b,stroke-width:2px,color:#611"
# Characters Mermaid could read as syntax, markup, directives or math.
_MERMAID_SPECIAL = frozenset('"#&<>`%$\\')
_MERMAID_NAMED = {'"': "#quot;", "<": "#lt;", ">": "#gt;"}
_DIAGRAM_NOTES = {
    "flow": "Arrows follow the order in which calls are first reached from each "
    "entrypoint; they do not always mean a direct call.",
    "dependencies": "An arrow points from a module to a module it imports. "
    "Thick red arrows and red nodes belong to an import cycle.",
}


# -- Mermaid ---------------------------------------------------------------


def mermaid_label(text: str) -> str:
    """A quoted Mermaid label showing ``text`` literally."""
    text = clean_text(text)
    special = _MERMAID_SPECIAL
    # Mermaid's preprocessor mangles entities after a colon on "style" lines.
    if "style" in text or "classDef" in text:
        special = special | {":"}
    escaped = "".join(_MERMAID_NAMED.get(c, f"#{ord(c)};") if c in special else c for c in text)
    return f'"{escaped or " "}"'


def mermaid_ids(prefix: str, names: Iterable) -> dict:
    """Map each name to a distinct node ID made of ``[A-Za-z0-9_]``.

    The prefix keeps IDs clear of Mermaid keywords such as ``end``.
    """
    result: dict = {}
    used: set[str] = set()
    for name in sorted(set(names)):
        text = "_".join(name) if isinstance(name, tuple) else name
        base = f"{prefix}_{re.sub(r'[^A-Za-z0-9_]', '_', text)}"
        candidate, number = base, 1
        while candidate in used:
            number += 1
            candidate = f"{base}_{number}"
        used.add(candidate)
        result[name] = candidate
    return result


def _architecture(graph: RepoGraph) -> tuple[list, list[tuple[str, str]]]:
    """Packages as ``(id, title, [(layer_id, layer, [(node_id, name)])])``, and
    the import edges between layer IDs.
    """
    groups: dict[str, dict[str, list[str]]] = {}
    for module in sorted(graph.modules):
        layers = groups.setdefault(module.package, {})
        layers.setdefault(module.layer, []).append(module.name)

    node_ids = mermaid_ids("m", (m.name for m in graph.modules))
    package_ids = mermaid_ids("p", groups)
    layer_ids = mermaid_ids("l", ((p, layer) for p, layers in groups.items() for layer in layers))
    order = {layer: index for index, layer in enumerate(_LAYERS)}
    packages = [
        (
            package_ids[package],
            package or "(top level)",
            [
                (
                    layer_ids[package, layer],
                    layer,
                    [(node_ids[name], name) for name in groups[package][layer]],
                )
                for layer in sorted(groups[package], key=lambda n: (order.get(n, len(order)), n))
            ],
        )
        for package in sorted(groups)
    ]

    group_of = {m.name: layer_ids[m.package, m.layer] for m in graph.modules}
    edges = {
        (group_of[d.source], group_of[d.target])
        for d in graph.dependencies
        if d.source in group_of and d.target in group_of
    }
    return packages, sorted((s, t) for s, t in edges if s != t)


def _chains(graph: RepoGraph) -> list[list[tuple[str, str]]]:
    """``(node_id, label)`` chains, one per flow: its label, then its steps."""
    # Flows never share nodes: merging them would suggest paths that do not exist.
    return [
        [(f"f{index}", flow.label)]
        + [
            (f"f{index}_{number}", step)
            for number, step in enumerate(flow.steps or (flow.entrypoint,))
        ]
        for index, flow in enumerate(sorted(graph.flows))
    ]


def _imports(graph: RepoGraph) -> tuple[dict[str, str], list, set[str]]:
    """Node IDs by module name, ``(source, target, cyclic)`` edges, cycle members."""
    edges = sorted({(d.source, d.target) for d in graph.dependencies})
    names = {m.name for m in graph.modules}
    names.update(name for edge in edges for name in edge)
    component = {name: index for index, cycle in enumerate(graph.cycles) for name in cycle}
    marked = [(s, t, s in component and component[s] == component.get(t)) for s, t in edges]
    node_ids = mermaid_ids("m", names)
    return node_ids, marked, set(component) & names


_NO_MODULES = "No Python modules found"
_NO_FLOWS = "No routes or CLI entrypoints detected"


def render_architecture_mermaid(graph: RepoGraph) -> str:
    """Modules grouped by package and layer, with the imports between groups."""
    lines = ["flowchart TD"]
    if not graph.modules:
        return "\n".join([*lines, f'    empty["{_NO_MODULES}"]'])

    packages, edges = _architecture(graph)
    for package_id, title, layers in packages:
        lines.append(f"    subgraph {package_id}[{mermaid_label(title)}]")
        for layer_id, layer, modules in layers:
            lines.append(f"        subgraph {layer_id}[{mermaid_label(layer)}]")
            lines.extend(f"            {node}[{mermaid_label(name)}]" for node, name in modules)
            lines.append("        end")
        lines.append("    end")
    lines.extend(f"    {source} --> {target}" for source, target in edges)
    return "\n".join(lines)


def render_flow_mermaid(graph: RepoGraph) -> str:
    """One left-to-right chain for every HTTP route and CLI entrypoint."""
    lines = ["flowchart LR"]
    if not graph.flows:
        return "\n".join([*lines, f'    empty["{_NO_FLOWS}"]'])

    for (start, label), *steps in _chains(graph):
        lines.append(f"    {start}([{mermaid_label(label)}])")
        previous = start
        for node, step in steps:
            lines.append(f"    {node}[{mermaid_label(step)}]")
            lines.append(f"    {previous} --> {node}")
            previous = node
    return "\n".join(lines)


def render_chart_mermaid(
    diagram: FlowchartDiagram, path_names: Mapping[str, str], chart_numbers: Mapping[str, int]
) -> str:
    """One chart of a blueprint's flow, where words say what a figure shows by its colors.

    ``path_names`` has the names of the paths, and ``chart_numbers`` the numbers of the detail
    charts, both by their ids.
    """
    ids = mermaid_ids("n", (node.id for node in diagram.nodes))
    lines = ["flowchart TD"]
    for node in diagram.nodes:
        label = ": ".join(text for text in (node.label, node.subtitle) if text)
        if node.opens in chart_numbers:
            label += f" (see chart {chart_numbers[node.opens]})"
        before, after = _CHART_SHAPES.get(node.kind, ("[", "]"))
        lines.append(f"    {ids[node.id]}{before}{mermaid_label(label)}{after}")
    for edge in diagram.edges:
        name = "Failure or stop" if edge.kind == "stop" else path_names.get(edge.path, "")
        label = f"{edge.label} ({name})" if edge.label and name else edge.label or name
        arrow = f"-->|{mermaid_label(label)}|" if label else "-->"
        lines.append(f"    {ids[edge.source]} {arrow} {ids[edge.target]}")
    return "\n".join(lines)


def render_dependency_mermaid(graph: RepoGraph) -> str:
    """Module imports, with the members and edges of cycles highlighted."""
    lines = ["flowchart LR"]
    node_ids, edges, members = _imports(graph)
    if not node_ids:
        return "\n".join([*lines, f'    empty["{_NO_MODULES}"]'])

    lines.extend(f"    {node}[{mermaid_label(name)}]" for name, node in node_ids.items())
    cyclic_edges: list[str] = []
    for index, (source, target, cyclic) in enumerate(edges):
        arrow = "==>|cycle|" if cyclic else "-->"
        lines.append(f"    {node_ids[source]} {arrow} {node_ids[target]}")
        if cyclic:
            cyclic_edges.append(str(index))  # linkStyle counts edges in order

    if members:
        lines.append(f"    classDef cycle {_CYCLE_STYLE}")
        lines.append(f"    class {','.join(node_ids[n] for n in sorted(members))} cycle")
    if cyclic_edges:
        lines.append(f"    linkStyle {','.join(cyclic_edges)} stroke:#c0392b,stroke-width:3px")
    return "\n".join(lines)


def _diagrams(graph: RepoGraph) -> list[tuple[str, str, str]]:
    return [
        ("architecture", "Architecture", render_architecture_mermaid(graph)),
        ("flow", "Request Flow", render_flow_mermaid(graph)),
        ("dependencies", "Module Dependencies", render_dependency_mermaid(graph)),
    ]


def _metrics(graph: RepoGraph) -> list[tuple[str, int]]:
    return [
        ("modules", len(graph.modules)),
        ("deps", len(graph.dependencies)),
        ("cycles", len(graph.cycles)),
        ("entrypoints", len(graph.flows)),
        ("parse_errors", len(graph.parse_errors)),
    ]


def _title(graph: RepoGraph) -> str:
    name = PurePosixPath(graph.repo_root).name or graph.repo_root
    return f"Atlas: {clean_text(name)}"


# -- Markdown --------------------------------------------------------------


def markdown_text(text: str) -> str:
    """``text`` as literal inline Markdown, including inside raw-HTML renderers."""
    return re.sub(r"([\\`*_\[\]|~])", r"\\\1", html.escape(clean_text(text), quote=False))


def render_markdown(graph: RepoGraph, notes: str = "") -> str:
    """A report with summary metrics and the three diagrams.

    ``notes`` is a section that is Markdown already, see ``notes.notes_markdown``.
    """
    lines = [
        f"# {markdown_text(_title(graph))}",
        "",
        "## Summary",
        "",
        "| Metric | Count |",
        "| --- | ---: |",
    ]
    lines.extend(f"| {name} | {count} |" for name, count in _metrics(graph))
    for key, heading, source in _diagrams(graph):
        lines.extend(["", f"## {heading}", ""])
        if key in _DIAGRAM_NOTES:
            lines.extend([_DIAGRAM_NOTES[key], ""])
        lines.extend(["```mermaid", source, "```"])
    if notes:
        lines.extend(["", notes])
    if graph.cycles:
        lines.extend(["", "## Cycles", ""])
        lines.extend(f"- {', '.join(map(markdown_text, cycle))}" for cycle in graph.cycles)
    if graph.parse_errors:
        lines.extend(["", "## Parse errors", ""])
        lines.extend(
            f"- {markdown_text(e.path)}: {markdown_text(e.error)}" for e in graph.parse_errors
        )
    return "\n".join(lines) + "\n"
