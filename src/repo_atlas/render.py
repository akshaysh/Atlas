"""Render a :class:`RepoGraph` as Mermaid diagrams, Markdown and HTML.

The HTML report draws its diagrams as inline SVG, laid out here, so that it needs
no third-party code or network access. The Mermaid sources and the SVG drawings
are built from the same nodes and edges.

Every name, path and label comes from the analyzed repository and is therefore
untrusted: it is escaped for whichever format it is written into.
"""
from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Iterable
from pathlib import PurePosixPath

from repo_atlas.models import RepoGraph

_LAYERS = ("entrypoint", "controller", "service", "model", "storage", "other")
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

def _clean(text: str) -> str:
    """Collapse ``text`` to one line of printable characters."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def _label(text: str) -> str:
    """A quoted Mermaid label showing ``text`` literally."""
    text = _clean(text)
    special = _MERMAID_SPECIAL
    # Mermaid's preprocessor mangles entities after a colon on "style" lines.
    if "style" in text or "classDef" in text:
        special = special | {":"}
    escaped = "".join(
        _MERMAID_NAMED.get(c, f"#{ord(c)};") if c in special else c for c in text)
    return f'"{escaped or " "}"'


def _ids(prefix: str, names: Iterable) -> dict:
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


# -- Diagram contents ------------------------------------------------------

def _architecture(graph: RepoGraph) -> tuple[list, list[tuple[str, str]]]:
    """Packages as ``(id, title, [(layer_id, layer, [(node_id, name)])])``, and
    the import edges between layer IDs."""
    groups: dict[str, dict[str, list[str]]] = {}
    for module in sorted(graph.modules):
        layers = groups.setdefault(module.package, {})
        layers.setdefault(module.layer, []).append(module.name)

    node_ids = _ids("m", (m.name for m in graph.modules))
    package_ids = _ids("p", groups)
    layer_ids = _ids("l", ((p, layer) for p, layers in groups.items() for layer in layers))
    order = {layer: index for index, layer in enumerate(_LAYERS)}
    packages = [
        (package_ids[package], package or "(top level)", [
            (layer_ids[package, layer], layer,
             [(node_ids[name], name) for name in groups[package][layer]])
            for layer in sorted(groups[package], key=lambda n: (order.get(n, len(order)), n))
        ])
        for package in sorted(groups)
    ]

    group_of = {m.name: layer_ids[m.package, m.layer] for m in graph.modules}
    edges = {(group_of[d.source], group_of[d.target]) for d in graph.dependencies
             if d.source in group_of and d.target in group_of}
    return packages, sorted((s, t) for s, t in edges if s != t)


def _chains(graph: RepoGraph) -> list[list[tuple[str, str]]]:
    """``(node_id, label)`` chains, one per flow: its label, then its steps."""
    # Flows never share nodes: merging them would suggest paths that do not exist.
    return [
        [(f"f{index}", flow.label)]
        + [(f"f{index}_{number}", step)
           for number, step in enumerate(flow.steps or (flow.entrypoint,))]
        for index, flow in enumerate(sorted(graph.flows))
    ]


def _imports(graph: RepoGraph) -> tuple[dict[str, str], list, set[str]]:
    """Node IDs by module name, ``(source, target, cyclic)`` edges, cycle members."""
    edges = sorted({(d.source, d.target) for d in graph.dependencies})
    names = {m.name for m in graph.modules}
    names.update(name for edge in edges for name in edge)
    component = {name: index for index, cycle in enumerate(graph.cycles) for name in cycle}
    marked = [(s, t, s in component and component[s] == component.get(t)) for s, t in edges]
    node_ids = _ids("m", names)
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
        lines.append(f"    subgraph {package_id}[{_label(title)}]")
        for layer_id, layer, modules in layers:
            lines.append(f"        subgraph {layer_id}[{_label(layer)}]")
            lines.extend(f"            {node}[{_label(name)}]" for node, name in modules)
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
        lines.append(f"    {start}([{_label(label)}])")
        previous = start
        for node, step in steps:
            lines.append(f"    {node}[{_label(step)}]")
            lines.append(f"    {previous} --> {node}")
            previous = node
    return "\n".join(lines)


def render_dependency_mermaid(graph: RepoGraph) -> str:
    """Module imports, with the members and edges of cycles highlighted."""
    lines = ["flowchart LR"]
    node_ids, edges, members = _imports(graph)
    if not node_ids:
        return "\n".join([*lines, f'    empty["{_NO_MODULES}"]'])

    lines.extend(f"    {node}[{_label(name)}]" for name, node in node_ids.items())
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


# -- SVG -------------------------------------------------------------------

_NODE_HEIGHT = 32
_MARGIN = 20


def _text_width(text: str) -> int:
    """Approximate width of ``text`` in the diagrams' 13px monospace font."""
    return 8 * sum(2 if unicodedata.east_asian_width(c) in "WF" else 1
                   for c in _clean(text))


def _text(x: float, y: float, text: str, anchor: str = "middle") -> str:
    return (f'<text x="{x:g}" y="{y:g}" text-anchor="{anchor}">'
            f"{html.escape(_clean(text))}</text>")


def _node(node: str, label: str, x: float, y: float, width: float,
          kind: str = "", radius: int = 4) -> str:
    """A labelled box whose left edge is at ``x`` and vertical center at ``y``."""
    return (f'<g class="node{kind}" data-id="{node}">'
            f'<rect x="{x:g}" y="{y - _NODE_HEIGHT / 2:g}" width="{width:g}" '
            f'height="{_NODE_HEIGHT}" rx="{radius}"/>'
            f"{_text(x + width / 2, y + 4, label)}</g>")


def _edge(source: str, target: str, path: str, key: str, cyclic: bool = False) -> str:
    kind, marker = (" cycle", f"cycle-{key}") if cyclic else ("", f"arrow-{key}")
    return (f'<path class="edge{kind}" data-from="{source}" data-to="{target}" '
            f'd="{path}" marker-end="url(#{marker})"/>')


def _svg(key: str, width: float, height: float, parts: list[str]) -> str:
    markers = "".join(
        f'<marker id="{kind}-{key}" class="{kind}" viewBox="0 0 10 10" refX="9" refY="5" '
        'markerWidth="9" markerHeight="9" markerUnits="userSpaceOnUse" orient="auto">'
        '<path d="M0 0L10 5L0 10z"/></marker>'
        for kind in ("arrow", "cycle"))
    return "\n".join([
        f'<svg width="{width:g}" height="{height:g}" viewBox="0 0 {width:g} {height:g}">',
        f"<defs>{markers}</defs>", *parts, "</svg>"])


def _empty_svg(key: str, message: str) -> str:
    width = _text_width(message) + 32
    return _svg(key, width + 2 * _MARGIN, _NODE_HEIGHT + 2 * _MARGIN, [
        _node("empty", message, _MARGIN, _MARGIN + _NODE_HEIGHT / 2, width)])


def _architecture_svg(graph: RepoGraph) -> str:
    """Package and layer boxes stacked top-down; imports run down the right side."""
    if not graph.modules:
        return _empty_svg("architecture", _NO_MODULES)
    packages, edges = _architecture(graph)
    layers = [layer for _, _, members in packages for layer in members]
    node_width = max(_text_width(name) for _, _, modules in layers
                     for _, name in modules) + 24
    columns = min(4, max(len(modules) for _, _, modules in layers))
    inner = max(columns * (node_width + 12) + 12,
                *(_text_width(title) + 24 for _, title, _ in packages))
    degree = {layer_id: 0 for layer_id, _, _ in layers}
    for edge in edges:
        for end in edge:
            degree[end] += 1

    parts: list[str] = []
    boxes: dict[str, tuple[float, float]] = {}  # layer ID -> top, height
    y = _MARGIN
    for _, title, members in packages:
        top, y = y, y + 28
        content: list[str] = []
        for layer_id, layer, modules in members:
            rows = (len(modules) + columns - 1) // columns
            # Tall enough to keep the ends of its edges apart.
            height = max(28 + rows * (_NODE_HEIGHT + 10), 10 * (degree[layer_id] + 1))
            boxes[layer_id] = y, height
            content.append(f'<rect class="layer" x="{_MARGIN + 12}" y="{y}" '
                           f'width="{inner}" height="{height}" rx="4"/>')
            content.append(_text(_MARGIN + 24, y + 18, layer, "start"))
            for index, (node, name) in enumerate(modules):
                row, column = divmod(index, columns)
                content.append(_node(
                    node, name, _MARGIN + 24 + column * (node_width + 12),
                    y + 28 + _NODE_HEIGHT / 2 + row * (_NODE_HEIGHT + 10), node_width))
            y += height + 10
        parts.append(f'<rect class="package" x="{_MARGIN}" y="{top}" '
                     f'width="{inner + 24}" height="{y - top}" rx="6"/>')
        parts.append(_text(_MARGIN + 12, top + 19, title, "start"))
        parts.extend(content)
        y += 20

    used = dict.fromkeys(degree, 0)

    def port(layer_id: str) -> float:
        used[layer_id] += 1
        top, height = boxes[layer_id]
        return top + height * used[layer_id] / (degree[layer_id] + 1)

    right = _MARGIN + 12 + inner
    # Short edges take the inner lanes.
    ordered = sorted(edges, key=lambda e: abs(boxes[e[0]][0] - boxes[e[1]][0]))
    for lane, (source, target) in enumerate(ordered):
        x = right + 32 + 12 * lane
        path = f"M{right} {port(source):g}H{x}V{port(target):g}H{right}"
        parts.append(_edge(source, target, path, "architecture"))
    return _svg("architecture", right + 32 + 12 * len(edges) + _MARGIN, y, parts)


def _flow_svg(graph: RepoGraph) -> str:
    """One row per flow, read from left to right."""
    if not graph.flows:
        return _empty_svg("flow", _NO_FLOWS)
    parts: list[str] = []
    width = 0
    y = _MARGIN + _NODE_HEIGHT / 2
    for chain in _chains(graph):
        x = _MARGIN
        for position, (node, label) in enumerate(chain):
            if position:
                parts.append(_edge(chain[position - 1][0], node,
                                   f"M{x} {y:g}H{x + 40}", "flow"))
                x += 40
            box = _text_width(label) + 24
            radius = 4 if position else _NODE_HEIGHT // 2
            parts.append(_node(node, label, x, y, box, radius=radius))
            x += box
        width = max(width, x)
        y += _NODE_HEIGHT + 20
    return _svg("flow", width + _MARGIN, y, parts)


def _back_edges(names: Iterable[str], edges: list) -> set[tuple[str, str]]:
    """Edges to reverse so that the import graph has no cycles (depth-first)."""
    targets: dict[str, list[str]] = {name: [] for name in names}
    for source, target, _ in edges:
        if source != target:
            targets[source].append(target)

    back: set[tuple[str, str]] = set()
    active: dict[str, bool] = {}  # present once visited; True while on the stack
    for root in targets:
        if root in active:
            continue
        active[root] = True
        stack = [(root, iter(targets[root]))]
        while stack:
            source, pending = stack[-1]
            target = next(pending, None)
            if target is None:
                active[source] = False
                stack.pop()
            elif target not in active:
                active[target] = True
                stack.append((target, iter(targets[target])))
            elif active[target]:
                back.add((source, target))
    return back


def _columns(names: Iterable[str], edges: list) -> tuple[list[list], list[list]]:
    """Layer the import graph into columns.

    Returns the columns and, for each edge, the items it passes through from left
    to right. Besides module names, a column holds an ``(edge, column)`` tuple
    for each edge crossing it, which keeps that edge clear of the column's boxes.
    """
    back = _back_edges(names, edges)
    ordered = [(t, s) if (s, t) in back else (s, t) for s, t, _ in edges]
    waiting = {name: 0 for name in names}
    following: dict[str, list[str]] = {name: [] for name in names}
    for source, target in ordered:
        if source != target:
            following[source].append(target)
            waiting[target] += 1

    rank = dict.fromkeys(waiting, 0)
    ready = [name for name, count in waiting.items() if not count]
    while ready:
        source = ready.pop()
        for target in following[source]:
            rank[target] = max(rank[target], rank[source] + 1)
            waiting[target] -= 1
            if not waiting[target]:
                ready.append(target)

    columns: list[list] = [[] for _ in range(max(rank.values()) + 1)]
    for name in rank:
        columns[rank[name]].append(name)
    routes: list[list] = []
    for index, (source, target) in enumerate(ordered):
        route = [source]
        for column in range(rank[source] + 1, rank[target]):
            columns[column].append((index, column))
            route.append((index, column))
        routes.append([*route, target])

    # Reduce crossings: order each column by the mean position of its neighbours.
    before: dict = {}
    after: dict = {}
    for route in routes:
        for left, right in zip(route, route[1:]):
            after.setdefault(left, []).append(right)
            before.setdefault(right, []).append(left)
    position = {item: i for column in columns for i, item in enumerate(column)}
    for sweep in range(4):
        neighbours = after if sweep % 2 else before
        for column in (reversed(columns) if sweep % 2 else columns):
            def mean(item):
                near = neighbours.get(item)
                return sum(position[n] for n in near) / len(near) if near else position[item]
            column.sort(key=mean)
            position.update((item, i) for i, item in enumerate(column))
    return columns, routes


def _dependency_svg(graph: RepoGraph) -> str:
    """Modules in columns, importers to the left of what they import."""
    node_ids, edges, members = _imports(graph)
    if not node_ids:
        return _empty_svg("dependencies", _NO_MODULES)
    columns, routes = _columns(node_ids, edges)

    def size(item) -> int:
        return _NODE_HEIGHT if isinstance(item, str) else 8

    heights = [sum(size(item) + 18 for item in column) for column in columns]
    place: dict = {}  # item -> left, center, width
    x = _MARGIN + 20
    for column, total in zip(columns, heights):
        width = max((_text_width(i) + 24 for i in column if isinstance(i, str)), default=24)
        y = _MARGIN + (max(heights) - total) / 2
        for item in column:
            place[item] = x, y + size(item) / 2, width
            y += size(item) + 18
        x += width + 80

    pairs = {(s, t) for s, t, _ in edges}
    parts: list[str] = []
    for (source, target, cyclic), route in zip(edges, routes):
        reverse = route[0] != source
        if source == target:
            left, y, width = place[source]
            end = left + width
            path = f"M{end:g} {y - 8:g}C{end + 36:g} {y - 30:g} {end + 36:g} {y + 30:g} {end:g} {y + 8:g}"
        else:
            # Two modules importing each other get one line for each direction.
            shift = (7 if reverse else -7) if (target, source) in pairs else 0
            left, y, width = place[route[0]]
            points = [(left + width, y + shift)]
            for item in route[1:-1]:
                left, y, width = place[item]
                points += [(left, y), (left + width, y)]
            left, y, _ = place[route[-1]]
            points.append((left, y + shift))
            if reverse:
                points.reverse()
            path = "M{:g} {:g}".format(*points[0])
            for index, ((x1, y1), (x2, y2)) in enumerate(zip(points, points[1:])):
                middle = (x1 + x2) / 2
                path += (f"L{x2:g} {y2:g}" if index % 2 else
                         f"C{middle:g} {y1:g} {middle:g} {y2:g} {x2:g} {y2:g}")
        parts.append(_edge(node_ids[source], node_ids[target], path,
                           "dependencies", cyclic))
    for name, node in node_ids.items():
        left, y, width = place[name]
        parts.append(_node(node, name, left, y, width,
                           " cycle" if name in members else ""))
    return _svg("dependencies", x - 80 + _MARGIN + 20, max(heights) + 2 * _MARGIN, parts)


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
    return f"Repo Atlas: {_clean(name)}"


# -- Markdown --------------------------------------------------------------

def _md(text: str) -> str:
    """``text`` as literal inline Markdown, including inside raw-HTML renderers."""
    return re.sub(r"([\\`*_\[\]|~])", r"\\\1", html.escape(_clean(text), quote=False))


def render_markdown(graph: RepoGraph) -> str:
    """A report with summary metrics and the three diagrams."""
    lines = [f"# {_md(_title(graph))}", "", "## Summary", "",
             "| Metric | Count |", "| --- | ---: |"]
    lines.extend(f"| {name} | {count} |" for name, count in _metrics(graph))
    for key, heading, source in _diagrams(graph):
        lines.extend(["", f"## {heading}", ""])
        if key in _DIAGRAM_NOTES:
            lines.extend([_DIAGRAM_NOTES[key], ""])
        lines.extend(["```mermaid", source, "```"])
    if graph.cycles:
        lines.extend(["", "## Cycles", ""])
        lines.extend(f"- {', '.join(map(_md, cycle))}" for cycle in graph.cycles)
    if graph.parse_errors:
        lines.extend(["", "## Parse errors", ""])
        lines.extend(f"- {_md(e.path)}: {_md(e.error)}" for e in graph.parse_errors)
    return "\n".join(lines) + "\n"


# -- HTML ------------------------------------------------------------------

_CSS = """
body { font-family: system-ui, sans-serif; margin: 2rem; color: #1d2430; }
.metrics { display: flex; gap: 1rem; flex-wrap: wrap; padding: 0; list-style: none; }
.metrics li { border: 1px solid #d5dae1; border-radius: 6px; padding: .5rem 1rem; }
.metrics strong { display: block; font-size: 1.5rem; }
[role=tablist] { border-bottom: 1px solid #d5dae1; }
[role=tab] { background: none; border: 0; border-bottom: 3px solid transparent;
  padding: .5rem 1rem; font: inherit; cursor: pointer; }
[role=tab][aria-selected=true] { border-bottom-color: #2563eb; font-weight: 600; }
.diagram { overflow: auto; }
svg { font: 13px ui-monospace, Consolas, monospace; fill: #1d2430; }
svg text { white-space: pre; }
.node rect { fill: #eef2ff; stroke: #4f6bb5; }
.layer { fill: #fff; stroke: #b8c0cc; stroke-dasharray: 4 3; }
.package { fill: #f7f8fa; stroke: #8b95a5; }
.edge { fill: none; stroke: #596475; stroke-width: 1.3; }
.edge.cycle { stroke: #c0392b; stroke-width: 3; }
.node.cycle rect { fill: #fde2e2; stroke: #c0392b; stroke-width: 2; }
marker.arrow path { fill: #596475; }
marker.cycle path { fill: #c0392b; }
pre { background: #f4f6f8; padding: 1rem; overflow: auto; }
table { border-collapse: collapse; }
th, td { border: 1px solid #d5dae1; padding: .35rem .7rem; text-align: left;
  vertical-align: top; }
"""

_SCRIPT = """
(function () {
  var tabs = document.querySelectorAll('[role=tab]');
  function select(chosen) {
    tabs.forEach(function (tab) {
      var active = tab === chosen;
      tab.setAttribute('aria-selected', String(active));
      document.getElementById(tab.getAttribute('aria-controls')).hidden = !active;
    });
  }
  tabs.forEach(function (tab) {
    tab.addEventListener('click', function () { select(tab); });
  });
  document.querySelector('[role=tablist]').hidden = false;
  select(tabs[0]);
})();
"""


def _table(headings: tuple[str, ...], rows: list[tuple[str, ...]], empty: str) -> str:
    if not rows:
        return f"<p>{html.escape(empty)}</p>"
    head = "".join(f"<th>{html.escape(h)}</th>" for h in headings)
    body = "\n".join(
        "<tr>" + "".join(f"<td>{html.escape(cell)}</td>" for cell in row) + "</tr>"
        for row in rows)
    return f"<table>\n<tr>{head}</tr>\n{body}\n</table>"


def _details(graph: RepoGraph) -> str:
    return "\n".join([
        "<h2>Entrypoints</h2>",
        _table(("Kind", "Label", "Handler", "Calls"),
               [(f.kind, f.label, f.entrypoint, " → ".join(f.steps)) for f in graph.flows],
               "No routes or CLI entrypoints detected."),
        "<h2>Cycles</h2>",
        _table(("Modules",), [(", ".join(c),) for c in graph.cycles], "No cycles detected."),
        "<h2>Parse errors</h2>",
        _table(("Path", "Error"), [(e.path, e.error) for e in graph.parse_errors],
               "No parse errors."),
    ])


def render_html(graph: RepoGraph) -> str:
    """A single-file tabbed viewer for the diagrams and analysis details."""
    title = html.escape(_title(graph))
    panels = []
    drawings = {"architecture": _architecture_svg, "flow": _flow_svg,
                "dependencies": _dependency_svg}
    for key, heading, source in _diagrams(graph):
        note = f"<p>{html.escape(_DIAGRAM_NOTES[key])}</p>\n" if key in _DIAGRAM_NOTES else ""
        panels.append((key, heading, (
            f"{note}<div class=\"diagram\">\n{drawings[key](graph)}\n</div>\n"
            "<details class=\"source\"><summary>Mermaid source</summary>\n"
            f"<pre>{html.escape(source)}</pre>\n</details>")))
    panels.append(("details", "Details", _details(graph)))

    tabs = "\n".join(
        f'<button type="button" role="tab" id="tab-{key}" aria-controls="panel-{key}">'
        f"{heading}</button>"
        for key, heading, _ in panels)
    sections = "\n".join(
        f'<section role="tabpanel" id="panel-{key}" aria-labelledby="tab-{key}">\n'
        f"{content}\n</section>"
        for key, _, content in panels)
    metrics = "\n".join(
        f"<li><strong>{count}</strong>{name}</li>" for name, count in _metrics(graph))
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>{_CSS}</style>
</head>
<body>
<h1>{title}</h1>
<ul class="metrics">
{metrics}
</ul>
<div role="tablist" hidden>
{tabs}
</div>
{sections}
<script>{_SCRIPT}</script>
</body>
</html>
"""
