"""Render a :class:`RepoGraph` as Mermaid diagrams, Markdown and HTML.

The HTML report draws its diagrams as inline SVG, laid out here, so that it needs
no third-party code or network access. Its colors, fonts and grid come from a
:class:`DesignProfile`. The Mermaid sources and the SVG drawings are built from the
same nodes and edges; the Mermaid sources carry no design profile styling.

Every name, path and label comes from the analyzed repository and is therefore
untrusted: it is escaped for whichever format it is written into.
"""
from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Iterable
from pathlib import PurePosixPath

from repo_atlas.design import DesignProfile, load_profile, render_tokens_css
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

class _Grid:
    """Diagram measurements, all whole multiples of the profile's grid unit.

    Coordinates are integers so that they are written exactly at any size.
    """

    def __init__(self, unit: int) -> None:
        self.unit = unit
        self.margin = self.up(20)
        self.pad = self.up(12)
        self.lane = self.up(12)  # between parallel edges
        self.heading = self.even(28)
        self.marker = self.even(8)
        self.arrow = self.up(32) + 2 * unit  # never shorter than its marker
        # At least two units on either side of the center, to offset edge ends.
        self.node_height = self.even(max(32, 4 * unit))

    def up(self, value: int) -> int:
        """``value`` rounded up to the grid."""
        return -(-value // self.unit) * self.unit

    def down(self, value: int) -> int:
        """``value`` rounded down to the grid."""
        return value // self.unit * self.unit

    def even(self, value: int) -> int:
        """``value`` rounded up so that its half is on the grid too."""
        return -(-value // (2 * self.unit)) * 2 * self.unit

    def box(self, label: str) -> int:
        """The width of a box around ``label``."""
        return self.even(_text_width(label) + 24)


def _text_width(text: str) -> int:
    """Approximate width of ``text`` in the diagrams' 13px monospace font."""
    return 8 * sum(2 if unicodedata.east_asian_width(c) in "WF" else 1
                   for c in _clean(text))


def _text(x: int, y: int, text: str, anchor: str = "middle") -> str:
    """One line of text, vertically centered on ``y`` by the stylesheet."""
    return f'<text x="{x}" y="{y}" text-anchor="{anchor}">{html.escape(_clean(text))}</text>'


def _node(grid: _Grid, node: str, label: str, x: int, y: int, width: int,
          kind: str = "") -> str:
    """A labelled box whose left edge is at ``x`` and vertical center at ``y``."""
    half = grid.node_height // 2
    pill = f' rx="{half}"' if kind == " focal" else ""
    return (f'<g class="node{kind}" data-id="{node}">'
            f'<rect x="{x}" y="{y - half}" width="{width}" '
            f'height="{grid.node_height}"{pill}/>'
            f"{_text(x + width // 2, y, label)}</g>")


def _edge(source: str, target: str, path: str, key: str, cyclic: bool = False) -> str:
    kind, marker = (" cycle", f"cycle-{key}") if cyclic else ("", f"arrow-{key}")
    return (f'<path class="edge{kind}" data-from="{source}" data-to="{target}" '
            f'd="{path}" marker-end="url(#{marker})"/>')


def _svg(grid: _Grid, key: str, width: int, height: int, parts: list[str]) -> str:
    size, half = grid.marker, grid.marker // 2
    markers = "".join(
        f'<marker id="{kind}-{key}" class="{kind}" viewBox="0 0 {size} {size}" '
        f'refX="{size}" refY="{half}" markerWidth="{size}" markerHeight="{size}" '
        'markerUnits="userSpaceOnUse" orient="auto">'
        f'<path d="M0 0L{size} {half}L0 {size}z"/></marker>'
        for kind in ("arrow", "cycle"))
    return "\n".join([
        f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        f"<defs>{markers}</defs>", *parts, "</svg>"])


def _empty_svg(grid: _Grid, key: str, message: str) -> str:
    width = grid.box(message)
    return _svg(grid, key, width + 2 * grid.margin, grid.node_height + 2 * grid.margin, [
        _node(grid, "empty", message, grid.margin,
              grid.margin + grid.node_height // 2, width)])


def _architecture_svg(graph: RepoGraph, grid: _Grid) -> str:
    """Package and layer boxes stacked top-down; imports run down the right side."""
    if not graph.modules:
        return _empty_svg(grid, "architecture", _NO_MODULES)
    packages, edges = _architecture(graph)
    margin, pad, heading = grid.margin, grid.pad, grid.heading
    layers = [layer for _, _, members in packages for layer in members]
    node_width = max(grid.box(name) for _, _, modules in layers for _, name in modules)
    columns = min(4, max(len(modules) for _, _, modules in layers))
    inner = max(columns * (node_width + pad) + pad,
                *(grid.box(title) for _, title, _ in packages))
    degree = {layer_id: 0 for layer_id, _, _ in layers}
    for edge in edges:
        for end in edge:
            degree[end] += 1

    parts: list[str] = []
    boxes: dict[str, tuple[int, int]] = {}  # layer ID -> top, height
    y = margin
    for _, title, members in packages:
        top, y = y, y + heading
        content: list[str] = []
        for layer_id, layer, modules in members:
            rows = (len(modules) + columns - 1) // columns
            # Tall enough to keep the ends of its edges apart.
            height = max(heading + rows * (grid.node_height + pad),
                         grid.lane * (degree[layer_id] + 1))
            boxes[layer_id] = y, height
            content.append(f'<rect class="layer" x="{margin + pad}" y="{y}" '
                           f'width="{inner}" height="{height}"/>')
            content.append(_text(margin + 2 * pad, y + heading // 2, layer, "start"))
            for index, (node, name) in enumerate(modules):
                row, column = divmod(index, columns)
                content.append(_node(
                    grid, node, name, margin + 2 * pad + column * (node_width + pad),
                    y + heading + grid.node_height // 2 + row * (grid.node_height + pad),
                    node_width))
            y += height + pad
        parts.append(f'<rect class="package" x="{margin}" y="{top}" '
                     f'width="{inner + 2 * pad}" height="{y - top}"/>')
        parts.append(_text(margin + pad, top + heading // 2, title, "start"))
        parts.extend(content)
        y += margin

    used = dict.fromkeys(degree, 0)

    def port(layer_id: str) -> int:
        used[layer_id] += 1
        top, height = boxes[layer_id]
        return top + grid.down(height * used[layer_id] // (degree[layer_id] + 1))

    right = margin + pad + inner
    lanes = right + pad + margin
    # Short edges take the inner lanes.
    ordered = sorted(edges, key=lambda e: abs(boxes[e[0]][0] - boxes[e[1]][0]))
    for lane, (source, target) in enumerate(ordered):
        path = f"M{right} {port(source)}H{lanes + grid.lane * lane}V{port(target)}H{right}"
        parts.append(_edge(source, target, path, "architecture"))
    return _svg(grid, "architecture", lanes + grid.lane * len(edges) + margin, y, parts)


def _flow_svg(graph: RepoGraph, grid: _Grid) -> str:
    """One row per flow, read from left to right, starting at a focal entrypoint."""
    if not graph.flows:
        return _empty_svg(grid, "flow", _NO_FLOWS)
    parts: list[str] = []
    width = 0
    y = grid.margin + grid.node_height // 2
    for chain in _chains(graph):
        x = grid.margin
        for position, (node, label) in enumerate(chain):
            if position:
                parts.append(_edge(chain[position - 1][0], node,
                                   f"M{x} {y}H{x + grid.arrow}", "flow"))
                x += grid.arrow
            box = grid.box(label)
            parts.append(_node(grid, node, label, x, y, box, "" if position else " focal"))
            x += box
        width = max(width, x)
        y += grid.node_height + grid.margin
    return _svg(grid, "flow", width + grid.margin, y - grid.node_height // 2, parts)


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


def _dependency_svg(graph: RepoGraph, grid: _Grid) -> str:
    """Modules in columns, importers to the left of what they import."""
    node_ids, edges, members = _imports(graph)
    if not node_ids:
        return _empty_svg(grid, "dependencies", _NO_MODULES)
    columns, routes = _columns(node_ids, edges)
    row_gap, column_gap = grid.up(16), grid.up(80)

    def size(item) -> int:
        return grid.node_height if isinstance(item, str) else grid.even(8)

    heights = [sum(size(item) + row_gap for item in column) for column in columns]
    place: dict = {}  # item -> left, center, width
    x = 2 * grid.margin
    for column, total in zip(columns, heights):
        width = max((grid.box(i) for i in column if isinstance(i, str)),
                    default=grid.up(24))
        y = grid.margin + grid.down((max(heights) - total) // 2)
        for item in column:
            place[item] = x, y + size(item) // 2, width
            y += size(item) + row_gap
        x += width + column_gap

    pairs = {(s, t) for s, t, _ in edges}
    offset = grid.up(8)
    parts: list[str] = []
    for (source, target, cyclic), route in zip(edges, routes):
        reverse = route[0] != source
        if source == target:
            left, y, width = place[source]
            end, reach, rise = left + width, grid.up(36), grid.up(28)
            path = (f"M{end} {y - offset}C{end + reach} {y - rise} "
                    f"{end + reach} {y + rise} {end} {y + offset}")
        else:
            # Two modules importing each other get one line for each direction.
            shift = (offset if reverse else -offset) if (target, source) in pairs else 0
            left, y, width = place[route[0]]
            points = [(left + width, y + shift)]
            for item in route[1:-1]:
                left, y, width = place[item]
                points += [(left, y), (left + width, y)]
            left, y, _ = place[route[-1]]
            points.append((left, y + shift))
            if reverse:
                points.reverse()
            path = "M{} {}".format(*points[0])
            for index, ((x1, y1), (x2, y2)) in enumerate(zip(points, points[1:])):
                middle = grid.down((x1 + x2) // 2)
                path += (f"L{x2} {y2}" if index % 2 else
                         f"C{middle} {y1} {middle} {y2} {x2} {y2}")
        parts.append(_edge(node_ids[source], node_ids[target], path,
                           "dependencies", cyclic))
    for name, node in node_ids.items():
        left, y, width = place[name]
        parts.append(_node(grid, node, name, left, y, width,
                           " cycle" if name in members else ""))
    return _svg(grid, "dependencies", x - column_gap + 2 * grid.margin,
                max(heights) + 2 * grid.margin, parts)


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

# Follows the profile's tokens. Every color here has to be one of those variables.
_CSS = """
*, *::before, *::after { box-sizing: border-box; }
[hidden] { display: none !important; }
body { max-width: 1280px; margin: 0 auto; padding: 32px 24px; background: var(--paper);
  color: var(--ink); font: 16px/24px var(--font-body); }
h1, h2 { font-family: var(--font-display); font-weight: 500; overflow-wrap: anywhere; }
h1 { margin: 8px 0 0; font-size: 40px; line-height: 48px; }
h2 { margin: 32px 0 12px; font-size: 24px; line-height: 32px; }
button { background: var(--paper); color: var(--ink); font: inherit; cursor: pointer; }
button:focus-visible, summary:focus-visible { outline: 2px solid var(--accent);
  outline-offset: 2px; }
.masthead { display: flex; flex-wrap: wrap; gap: 16px; align-items: flex-start;
  justify-content: space-between; padding-bottom: 24px;
  border-bottom: 1px solid var(--rule); }
.badge { display: inline-block; margin: 0; padding: 0 8px; color: var(--muted);
  border: 1px solid var(--rule); border-radius: var(--radius);
  font: 12px/24px var(--font-mono); }
.badge strong { color: var(--accent); font-weight: 600; }
.theme-toggle { padding: 4px 12px; border: 1px solid var(--rule);
  border-radius: var(--radius); font-size: 14px; }
.theme-toggle:hover { border-color: var(--accent); }
.metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(144px, 1fr));
  gap: 12px; margin: 24px 0; padding: 0; list-style: none; }
.metrics li { padding: 12px 16px; background: var(--paper-alt); color: var(--muted);
  border: 1px solid var(--rule); border-radius: var(--radius); font-size: 14px; }
.metrics strong { display: block; color: var(--ink); font: 500 32px/40px var(--font-display); }
[role=tablist] { display: flex; flex-wrap: wrap; border-bottom: 1px solid var(--rule); }
[role=tab] { padding: 8px 16px; border: 0; border-bottom: 2px solid var(--paper);
  color: var(--muted); }
[role=tab][aria-selected=true] { border-bottom-color: var(--accent); color: var(--ink); }
[role=tabpanel] { padding-top: 16px; }
[role=tabpanel] > p { color: var(--muted); }
.diagram { overflow: auto; border: 1px solid var(--rule); border-radius: var(--radius); }
.source { margin-top: 16px; }
summary { color: var(--muted); cursor: pointer; }
pre { padding: 16px; overflow: auto; background: var(--paper-alt);
  border: 1px solid var(--rule); border-radius: var(--radius);
  font: 13px/20px var(--font-mono); }
table { width: 100%; border-collapse: collapse; }
th, td { padding: 8px 12px 8px 0; border-bottom: 1px solid var(--rule); text-align: left;
  vertical-align: top; overflow-wrap: anywhere; }
th { color: var(--muted); font-weight: 500; }
td { font: 13px/20px var(--font-mono); }
footer { margin-top: 32px; padding-top: 16px; border-top: 1px solid var(--rule);
  color: var(--muted); font-size: 14px; }
svg { display: block; font: 13px var(--font-mono); fill: var(--ink); }
svg > text { fill: var(--muted); }
svg text { white-space: pre; dominant-baseline: central; }
svg rect { stroke: var(--rule); stroke-width: var(--stroke-width); }
.package, .layer, .node:not(.focal) rect { rx: var(--radius); }
.package { fill: var(--paper-alt); }
.layer { fill: var(--paper); stroke-dasharray: 4 4; }
.node rect { fill: var(--paper); stroke: var(--muted); }
.node.focal rect { fill: var(--accent-tint); stroke: var(--accent); }
.node.cycle rect { fill: var(--danger-tint); stroke: var(--danger); }
.edge { fill: none; stroke: var(--muted); stroke-width: var(--stroke-width); }
.edge.cycle { stroke: var(--danger); stroke-width: calc(2 * var(--stroke-width)); }
marker.arrow path { fill: var(--muted); }
marker.cycle path { fill: var(--danger); }
"""

_SCRIPT = """
(function () {
  var root = document.documentElement;
  var toggle = document.getElementById('theme-toggle');
  var system = window.matchMedia('(prefers-color-scheme: dark)');
  function next() {
    var theme = root.getAttribute('data-theme') || (system.matches ? 'dark' : 'light');
    return theme === 'dark' ? 'light' : 'dark';
  }
  function label() { toggle.textContent = 'Switch to ' + next() + ' theme'; }
  // Storage may be unavailable, as for some local files.
  try {
    var saved = localStorage.getItem('repo-atlas-theme');
    if (saved === 'light' || saved === 'dark') { root.setAttribute('data-theme', saved); }
  } catch (error) {}
  toggle.addEventListener('click', function () {
    var theme = next();
    root.setAttribute('data-theme', theme);
    try { localStorage.setItem('repo-atlas-theme', theme); } catch (error) {}
    label();
  });
  system.addEventListener('change', label);
  label();
  toggle.hidden = false;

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


def render_html(graph: RepoGraph, *, profile: DesignProfile | None = None) -> str:
    """A single-file tabbed viewer for the diagrams and analysis details.

    ``profile`` sets its design; the default is the ``claude-editorial`` preset.
    """
    if profile is None:
        profile = load_profile()
    grid = _Grid(profile.layout.grid_unit)
    title = html.escape(_title(graph))
    panels = []
    drawings = {"architecture": _architecture_svg, "flow": _flow_svg,
                "dependencies": _dependency_svg}
    for key, heading, source in _diagrams(graph):
        note = f"<p>{html.escape(_DIAGRAM_NOTES[key])}</p>\n" if key in _DIAGRAM_NOTES else ""
        panels.append((key, heading, (
            f"{note}<div class=\"diagram\">\n{drawings[key](graph, grid)}\n</div>\n"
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
    badge = html.escape(_clean(profile.name))
    if profile.brand.label.strip():
        badge = f"<strong>{html.escape(_clean(profile.brand.label))}</strong> · {badge}"
    footer = (f"<footer>{html.escape(_clean(profile.brand.footer))}</footer>\n"
              if profile.brand.footer.strip() else "")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
{render_tokens_css(profile)}{_CSS}</style>
</head>
<body>
<header class="masthead">
<div>
<p class="badge">{badge}</p>
<h1>{title}</h1>
</div>
<button type="button" class="theme-toggle" id="theme-toggle" hidden>Switch theme</button>
</header>
<ul class="metrics">
{metrics}
</ul>
<div role="tablist" hidden>
{tabs}
</div>
{sections}
{footer}<script>{_SCRIPT}</script>
</body>
</html>
"""
