"""Draw the main route through a repository as a flowchart: an HTML fragment.

``build_flowchart`` takes the steps from the ``flow`` of a blueprint or from the main
route, and never makes up a step. ``render_flowchart_panel`` draws them: the shape of a
node says what it is, and the main route runs straight down with its branches beside it.

A step may open a detail chart, which is drawn in the same way, as a chart of its own. The
main chart has the number 1, and the details follow in the order of the blueprint.

As in ``arch_view``, every text is untrusted and is escaped where it is written.

Nodes stand on a grid. A line that does not simply lead to its neighbour turns in the
gutters between the columns and in the channels between the rows, where it has a lane or
track of its own.
"""

from __future__ import annotations

import html
import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

from atlas.analysis.views import MainRouteView
from atlas.blueprint.spec import (
    ARCH_FILENAME,
    DetailChart,
    FlowchartDiagram,
    FlowEdge,
    FlowNode,
    FlowPath,
    can_be_bypassed,
    flow_from_blueprint,
)
from atlas.common.checks import as_object
from atlas.common.text import clean_text, escape_text, highest, text_width
from atlas.output.svg import (
    BOX_BORDER,
    BYPASS_MARK,
    MIN_WIDTH,
    PATH_CSS,
    Swatch,
    diagram_panel,
    draw_arrow,
    draw_origin,
    draw_path_arrow,
    draw_pill,
    fit_mono,
    fit_text,
    line_swatch,
    node_ends,
    num,
    open_node,
    path_name,
    path_style,
    path_swatches,
    pill_width,
    shape_swatch,
)

# -- Content ---------------------------------------------------------------


def build_flowchart(
    main_route: MainRouteView, *, arch_spec: dict | None = None
) -> FlowchartDiagram:
    """The flowchart of a blueprint whose ``flow`` has ``nodes``, or of ``main_route``.

    Raises ``ValueError`` for an invalid blueprint.
    """
    if arch_spec is not None and "flow" in as_object(arch_spec, ARCH_FILENAME):
        flow = as_object(arch_spec["flow"], f"flow in {ARCH_FILENAME}")
        if "nodes" in flow:
            return flow_from_blueprint(flow)
    return _from_route(main_route)


def numbered_details(diagram: FlowchartDiagram) -> list[tuple[int, DetailChart]]:
    """The detail charts of a flow with their numbers, which start after the main chart."""
    return list(enumerate(diagram.details, 2))


def chart_title(number: int, chart: DetailChart) -> str:
    return f"Chart {number}: {chart.title}"


def _from_route(route: MainRouteView) -> FlowchartDiagram:
    """The steps of ``route``, where one that goes on, but not always, is a decision.

    The first step stays the start. If it decides, a diamond below it has its detail, or
    its label again if it has no detail, and the branches leave from there.
    The labels do not say yes or no, as a route does not tell which answer goes on.
    """
    steps = route.steps
    nodes: list[FlowNode] = []
    edges: list[FlowEdge] = []
    stops: list[FlowNode] = []
    notes: list[str] = [route.note]
    leaving: list[str] = []  # the node that the lines out of each step leave from
    for index, step in enumerate(steps):
        name = f"step-{index + 1}"
        decides = index < len(steps) - 1 and bool(
            step.stop_reason or any(other.label == step.loop_to for other in steps)
        )
        kind = (
            "start"
            if index == 0
            else "end" if index == len(steps) - 1 else "decision" if decides else "step"
        )
        # What enters the route is worth knowing, and is not a step itself.
        subtitle = step.detail or (route.selected if index == 0 else "")
        # Only the steps of an automatic route are areas.
        area = step.label if route.source == "automatic" else ""
        if index:
            before = leaving[-1]
            label = "Continue" if nodes[-1].kind == "decision" else ""
            edges.append(FlowEdge(before, name, label, "happy"))
        if index == 0 and decides:
            nodes += [
                FlowNode(name, step.label, route.selected, kind, area),
                FlowNode("check-1", step.detail or step.label, kind="decision", area=area),
            ]
            edges.append(FlowEdge(name, "check-1", kind="happy"))
            leaving.append("check-1")
        else:
            nodes.append(FlowNode(name, step.label, subtitle, kind, area))
            leaving.append(name)
    for index, step in enumerate(steps):
        name = leaving[index]
        if step.stop_reason:
            stops.append(FlowNode(f"stop-{index + 1}", step.stop_reason, kind="stop"))
            edges.append(FlowEdge(name, f"stop-{index + 1}", "Stop", "stop"))
        if step.loop_to:
            # The last one before this step if several have the same label, or else itself.
            matching = [i for i, other in enumerate(steps) if other.label == step.loop_to]
            earlier = [i for i in matching if i < index]
            if matching:
                target_idx = earlier[-1] if earlier else index if index in matching else matching[0]
                edges.append(FlowEdge(name, f"step-{target_idx + 1}", "Loop", "loop"))
            else:
                notes.append(
                    f"“{step.label}” can go back to “{step.loop_to}”, "
                    "which is not one of the steps."
                )
    return FlowchartDiagram(
        tuple(nodes + stops), tuple(edges), route.source, " ".join(note for note in notes if note)
    )


# -- Layout ----------------------------------------------------------------

_MARGIN = 32
_WIDTH = 320  # so that a subtitle of 36 characters fits on one line, also in a diamond
_HEIGHT, _DECISION_HEIGHT = 80, 164  # each has room for two lines of label and of subtitle
_OPENS_HEIGHT = 100  # of a step that opens a chart, with a line that names it
_STRIP, _INSET = 7, 4  # width of a strip, and from an outline to the one inside of it
_MAX_COLUMNS = 4
_SLOTS = (14, 26)  # offsets of lines from the middle of a node's side
_MORE_SLOTS = (36, 7, 20)  # only where many lines meet, as some of these are close together
_LANE = 16
_TRACK = 12
_SIDE = 20  # between a node and the nearest lane; an arrowhead fits into it
_CHANNEL_TOP, _CHANNEL_BOTTOM = 32, 16  # of a channel: for labels, and for arrowheads
_PATH_ROOM = 20  # more in a channel if there are paths, to show enough of a dashed line
_PILL_TEXT = 110
_TITLE_LINE, _SUB_LINE = 18, 16
_NOTE_WIDTH = 880  # of the note if there is nothing else to draw
_PADDING = 8  # between text and the outline, at the corners of the text

Cell = tuple[int, int]  # row and column


@dataclass
class _Shape:
    node: FlowNode
    row: int
    column: int
    x: float = 0  # of the center
    y: float = 0
    chart: int = 0  # number of the chart that it opens, or 0
    outline: str = ""  # class of the second outline of a node that opens a chart
    strip: str = ""  # class of the strip along its left side, if it has one

    @property
    def height(self) -> int:
        if self.node.kind == "decision":
            return _DECISION_HEIGHT
        return _OPENS_HEIGHT if self.chart else _HEIGHT

    @property
    def padding(self) -> int:
        """Between the outline and the texts, which are centered."""
        return _PADDING + (_STRIP if self.strip else 0) + (_INSET if self.chart else 0)

    def side(self, right: bool, offset: float) -> tuple[float, float]:
        """The point of the outline on one side, at ``offset`` from the middle."""
        reach = self.reach(offset)
        return self.x + (reach if right else -reach), self.y + offset

    def reach(self, offset: float) -> float:
        """How far the outline is from the vertical axis, at ``offset`` from the middle."""
        half = self.height / 2
        inset = 0.0
        if self.node.kind == "decision":
            inset = abs(offset) / half * _WIDTH / 2
        elif _node_kind(self.node) != "step":
            inset = half - math.sqrt(half**2 - offset**2)
        return _WIDTH / 2 - inset


@dataclass(eq=False)
class _Route:
    edge: FlowEdge
    source: _Shape
    target: _Shape
    label: str
    way: str = "around"  # down | level | around
    leaves: int = 0  # gutter; gutter n is on the left of column n
    arrives: int = 0
    start: float = 0  # offset from the middle of the side
    end: float = 0
    lanes: dict[int, float] = field(default_factory=dict)  # gutter to x
    channel: int | None = None  # channel n is above row n
    track: float = 0
    points: list[tuple[float, float]] = field(default_factory=list)


def _grid(diagram: FlowchartDiagram) -> dict[str, Cell]:
    """A cell for each node: the main route in the first column, branches beside it."""
    following: dict[str, list[FlowEdge]] = {node.id: [] for node in diagram.nodes}
    for edge in diagram.edges:
        if edge.kind != "loop" and edge.source in following and edge.target in following:
            following[edge.source].append(edge)
    cells: dict[str, Cell] = {}
    taken: set[Cell] = set()

    def put(name: str, cell: Cell) -> None:
        cells[name] = cell
        taken.add(cell)

    roots = sorted(diagram.nodes, key=lambda node: node.kind != "start")
    for root in roots:
        if root.id in cells:
            continue
        row = max((row for row, _ in taken), default=-1) + 1
        name: str | None = root.id
        added = []
        while name is not None:
            put(name, (row, 0))
            added.append(name)
            row += 1
            onward = [
                edge for edge in following[name] if edge.target not in cells and edge.kind != "stop"
            ]
            onward.sort(key=lambda edge: edge.kind != "happy")
            name = onward[0].target if onward else None
        # The list grows while it is read, so nearer branches are placed first.
        for name in added:
            row, column = cells[name]
            for edge in following[name]:
                if edge.target not in cells:
                    put(edge.target, _free_cell(row, column, taken))
                    added.append(edge.target)
    return cells


def _free_cell(row: int, column: int, taken: set[Cell]) -> Cell:
    """The best free cell for a node that follows the one at ``row`` and ``column``."""
    beside = min(column + 1, _MAX_COLUMNS - 1)
    options = [(row, beside)] if column == 0 else [(row + 1, column), (row, beside)]
    for option in options:
        if option not in taken:
            return option
    row += 1
    while (row, beside) in taken:
        row += 1
    return row, beside


def _routes(diagram: FlowchartDiagram, shapes: dict[str, _Shape]) -> list[_Route]:
    """Decide which way each line goes, and where on a node it starts and ends."""
    occupied = {(shape.row, shape.column) for shape in shapes.values()}
    routes = [
        _Route(edge, shapes[edge.source], shapes[edge.target], fit_mono(edge.label, _PILL_TEXT))
        for edge in diagram.edges
        if edge.source in shapes and edge.target in shapes
    ]
    # Offsets in use, by row and gutter. Nodes on both sides of a gutter share them, so
    # that no line that leaves one lies on a line that arrives at the other.
    used: dict[Cell, set[float]] = defaultdict(set)
    # What arrives at such an offset: the node, and what the color of the arrow stands for.
    arriving: dict[tuple[Cell, float], tuple[str, str]] = {}
    down: set[Cell] = set()
    for route in routes:
        source, target = route.source, route.target
        if source.column == target.column and source.row < target.row:
            between = {(row, source.column) for row in range(source.row + 1, target.row)}
            if not between & occupied and (source.row, source.column) not in down:
                down.add((source.row, source.column))
                route.way = "down"
        elif source.row == target.row and source is not target:
            low, high = sorted((source.column, target.column))
            gutters = [(source.row, gutter) for gutter in range(low + 1, high + 1)]
            between = {(source.row, column) for column in range(low + 1, high)}
            if not between & occupied and not any(used[gutter] for gutter in gutters):
                route.way = "level"
                for gutter in gutters:
                    used[gutter].add(0)

    def offset(route: _Route, shape: _Shape, gutter: int, up: bool) -> float:
        cell = (shape.row, gutter)
        taken = used[cell]
        first, second = (-1, 1) if up else (1, -1)
        options = [0, *(sign * slot for sign in (first, second) for slot in _SLOTS)]
        look = "stop" if route.edge.kind == "stop" else f"path {route.edge.path}"
        what = (shape.node.id, look) if shape is route.target else None
        # Where many lines meet, those that say the same share an end. Others only do if
        # there are more than a node has room for.
        chosen = next((option for option in options if option not in taken), None)
        if chosen is None:
            more = [sign * slot for slot in _MORE_SLOTS for sign in (first, second)]
            same = [slot for slot in options if what and arriving.get((cell, slot)) == what]
            free = [slot for slot in more if slot not in taken]
            chosen = [*same, *free, options[1]][0]
        taken.add(chosen)
        if what:
            arriving.setdefault((cell, chosen), what)
        return chosen

    # A line back to its own node needs two ends that are apart, so it chooses first.
    for route in sorted(routes, key=lambda route: route.source is not route.target):
        if route.way != "around":
            continue
        source, target = route.source, route.target
        if source.column == target.column:
            route.leaves = source.column + (route.edge.kind != "loop")
            route.arrives = route.leaves
        elif source.column < target.column:
            route.leaves, route.arrives = source.column + 1, target.column
        else:
            route.leaves, route.arrives = source.column, target.column + 1
        if source is target:
            taken = used[source.row, route.leaves]
            slot = next(
                (slot for slot in reversed(_SLOTS) if not {slot, -slot} & taken), _SLOTS[-1]
            )
            taken |= {slot, -slot}
            route.start, route.end = slot, -slot
            continue
        up = target.row < source.row
        if route.leaves != route.arrives:
            route.channel = target.row if target.row > source.row else target.row + 1
        route.start = offset(route, source, route.leaves, up)
        route.end = offset(route, target, route.arrives, not up)
    return routes


def _shapes(
    diagram: FlowchartDiagram, paths: Sequence[FlowPath], details: Sequence[tuple[int, DetailChart]]
) -> dict[str, _Shape]:
    cells = _grid(diagram)
    shapes = {node.id: _Shape(node, *cells[node.id]) for node in diagram.nodes}
    charts = {chart.id: (number, chart) for number, chart in details}
    for shape in shapes.values():
        if shape.node.opens in charts:
            shape.chart, chart = charts[shape.node.opens]
            if path_name(chart.path, paths):
                shape.outline = path_style(chart.path, paths)
    if paths:
        touching: dict[str, set[str]] = defaultdict(set)
        for edge in _known_edges(diagram):
            for end in (edge.source, edge.target):
                touching[end].add(_path_style(edge, paths))
        others = {path_style(path.id, paths) for path in paths[1:]}
        for name, shape in shapes.items():
            if _node_kind(shape.node) == "step" and len(touching[name]) == 1:
                shape.strip = next(iter(touching[name] & others), "")
    return shapes


def _place(
    diagram: FlowchartDiagram,
    paths: Sequence[FlowPath] = (),
    details: Sequence[tuple[int, DetailChart]] = (),
) -> tuple[float, float, list[_Shape], list[_Route]]:
    """Width, height, and everything in its place."""
    shapes = _shapes(diagram, paths, details)
    routes = _routes(diagram, shapes)
    rows = max(shape.row for shape in shapes.values()) + 1
    columns = max(shape.column for shape in shapes.values()) + 1

    y: float = _MARGIN
    for row in range(rows + 1):
        tracks = [route for route in routes if route.channel == row]
        if 0 < row < rows or tracks:
            y += _CHANNEL_TOP
            for route in tracks:
                route.track = y
                y += _TRACK
            y += _CHANNEL_BOTTOM + (_PATH_ROOM if paths else 0)
        members = [shape for shape in shapes.values() if shape.row == row]
        height = max((shape.height for shape in members), default=0)
        for shape in members:
            shape.y = y + height / 2
        y += height

    x: float = _MARGIN
    for gutter in range(columns + 1):
        lines = [r for r in routes if r.way == "around" and gutter in (r.leaves, r.arrives)]
        # Short lines stay close to the nodes, inside the long ones.
        lines.sort(key=lambda r: abs(r.source.row - r.target.row), reverse=gutter == 0)
        labels = [
            pill_width(r.label)
            for r in routes
            if r.way == "level" and min(r.source.column, r.target.column) + 1 == gutter
        ]
        if lines or labels or 0 < gutter < columns:
            x += max([_SIDE, *(label + 12 for label in labels)])
            for route in lines:
                # A label is on the line's last lane, which is as wide as the label.
                label = pill_width(route.label) if gutter == route.arrives else 0
                room = max(_LANE, label + 8)
                route.lanes[gutter] = x + room / 2
                x += room
            x += _SIDE
        if gutter < columns:
            for shape in shapes.values():
                if shape.column == gutter:
                    shape.x = x + _WIDTH / 2
            x += _WIDTH

    for route in routes:
        route.points = _points(route)
    return x + _MARGIN, y + _MARGIN, list(shapes.values()), routes


def _points(route: _Route) -> list[tuple[float, float]]:
    source, target = route.source, route.target
    if route.way == "down":
        return [(source.x, source.y + source.height / 2), (target.x, target.y - target.height / 2)]
    if route.way == "level":
        right = source.column < target.column
        return [source.side(right, 0), target.side(not right, 0)]
    start = source.side(route.leaves > source.column, route.start)
    end = target.side(route.arrives > target.column, route.end)
    first, last = route.lanes[route.leaves], route.lanes[route.arrives]
    points = [start, (first, start[1])]
    if route.channel is not None:
        points += [(first, route.track), (last, route.track)]
    return [*points, (last, end[1]), end]


def _label_place(route: _Route, routes: list[_Route]) -> tuple[float, float]:
    """The center of a line's label, where no other line passes behind it."""
    (x, y), (next_x, _) = route.points[:2]
    if route.way == "down":
        return x, y + _CHANNEL_TOP / 2
    if route.way == "level":
        half = pill_width(route.label) / 2 + 6
        # Always at the left end of the gutter, which is kept free of lanes.
        left = route.source if route.source.column < route.target.column else route.target
        return left.x + _WIDTH / 2 + half, y
    x, end = route.points[-2]
    start = route.points[-3][1]
    half = pill_width(route.label) / 2
    crossing = [
        a[1]
        for other in routes
        for a, b in zip(other.points, other.points[1:], strict=False)
        if a[1] == b[1] and min(a[0], b[0]) < x + half and max(a[0], b[0]) > x - half
    ]
    low, high = sorted((start, end))
    options = [low + step for step in range(0, int(high - low) + 1, 2)] or [low]
    middle = (low + high) / 2

    def rank(option: float) -> tuple[float, float]:
        clear = min((abs(option - line) for line in crossing), default=math.inf)
        return -min(clear, 12), abs(option - middle)

    return x, min(options, key=rank)


# -- Panel -----------------------------------------------------------------

_NODE_STYLES = {
    "start": "f-start",
    "step": "f-step",
    "decision": "f-decision",
    "end": "d-focal",
    "stop": "f-stop",
}
_NODE_NAMES = {
    "start": "Start",
    "step": "Step",
    "decision": "Decision",
    "end": "End",
    "stop": "Stops here",
}
_EDGE_STYLES = {
    "happy": ("d-strong", "Main route"),
    "branch": ("d-branch", "Branch"),
    "loop": ("d-dashed d-change", "Loop back"),
    "stop": ("d-danger", "Stop"),
}

_CSS = """
.canvas-card .f-start .d-box { stroke: var(--ink); }
.canvas-card .f-decision .d-box { fill: var(--paper-alt); stroke: var(--structure); }
.canvas-card .f-stop .d-box { fill: var(--danger-tint); stroke: var(--danger); }
.canvas-card .f-note { margin: 0; padding: 0 24px 12px; color: var(--muted); }
"""
_OPENS_CSS = f"""
.canvas-card .d-outline {{ fill: none; stroke: var(--structure);
  stroke-width: {BOX_BORDER}; }}
.canvas-card a[href] {{ cursor: pointer; }}
.canvas-card a[href]:hover .d-box {{ stroke: var(--accent); }}
.canvas-card a[href]:focus {{ outline: none; }}
.canvas-card a[href]:focus-visible .d-box {{ stroke: var(--accent); stroke-width: 3; }}
"""


def _known_edges(diagram: FlowchartDiagram) -> list[FlowEdge]:
    known = {node.id for node in diagram.nodes}
    return [edge for edge in diagram.edges if {edge.source, edge.target} <= known]


def flowchart_legend(diagram: FlowchartDiagram, paths: Sequence[FlowPath] = ()) -> list[Swatch]:
    """The kinds of nodes and lines that are drawn for ``diagram``.

    If the blueprint has ``paths``, the legend has those that occur instead of the lines.
    """
    node_kinds = {_node_kind(node) for node in diagram.nodes}
    edges = _known_edges(diagram)
    swatches = [
        shape_swatch(_NODE_STYLES[kind], _outline(kind, 12, 7, 22, 12), name)
        for kind, name in _NODE_NAMES.items()
        if kind in node_kinds
    ]
    if paths:
        return swatches + path_swatches({_path_style(edge, paths) for edge in edges}, paths)
    styles = {_edge_style(edge) for edge in edges}
    return swatches + [line_swatch(*style) for style in _EDGE_STYLES.values() if style in styles]


def render_flowchart_panel(
    diagram: FlowchartDiagram,
    paths: Sequence[FlowPath] = (),
    *,
    details: Sequence[tuple[int, DetailChart]] | None = None,
    name: str = "Flowchart",
    in_report: bool = False,
) -> str:
    """``diagram`` as an HTML fragment with its own style sheet.

    It needs the CSS variables of a profile, see ``design.render_tokens_css``. A node with
    an area has its name in ``data-area``, as the cards of the map do.

    ``paths`` are those of the blueprint, see ``svg.paths_of``; with them, each line looks like
    its path. ``details`` are the charts that a node may open, see ``numbered_details``. They
    are those of ``diagram`` by default, but a detail chart has to be given them. ``name`` is
    for whoever cannot see the drawing. ``in_report`` adds what the script of the report needs,
    and links to the charts, which only the report has on the same page.
    """
    details = numbered_details(diagram) if details is None else details
    legend = "Legend · Shape carries type"
    if not diagram.nodes:
        note = diagram.note or "There are no steps to show."
        return diagram_panel(
            _CSS,
            name,
            MIN_WIDTH,
            120,
            [
                '<text class="d-sub" x="600" y="64" text-anchor="middle">'
                f"{fit_text(note, _NOTE_WIDTH, 12)}</text>"
            ],
            legend,
            (),
        )
    width, height, shapes, routes = _place(diagram, paths, details)
    numbers = {node.id: number for number, node in enumerate(diagram.nodes)} if in_report else {}

    def ends(route: _Route) -> str:
        if not numbers:
            return ""
        return node_ends(numbers[route.source.node.id], numbers[route.target.node.id])

    parts = [_route_svg(route, paths, ends(route)) for route in routes]
    # Above all lines, as a line may have to pass close to the label of another.
    for route in routes:
        pill = draw_pill(route.label, *_label_place(route, routes))
        parts.append(f"<g{ends(route)}>{pill}</g>" if pill and numbers else pill)
    parts += [_shape_svg(shape, numbers.get(shape.node.id)) for shape in shapes]
    if paths:
        parts += [
            draw_origin(route.points[0], _path_style(route.edge, paths), ends(route))
            for route in routes
        ]

    css = _CSS + (PATH_CSS if paths else "")
    if any(shape.chart for shape in shapes):
        css += _OPENS_CSS + "".join(
            f".canvas-card .d-outline.d-path-{number} {{ stroke: var(--path-{number}); }}\n"
            for number in range(1, len(paths) + 1)
        )
    panel = diagram_panel(css, name, width, height, parts, legend, flowchart_legend(diagram, paths))
    if diagram.note:
        note = f'<p class="f-note">{html.escape(clean_text(diagram.note))}</p>'
        panel = panel.replace('<div class="legend-bar">', f'{note}\n<div class="legend-bar">', 1)
    return panel


def _route_svg(route: _Route, paths: Sequence[FlowPath], ends: str) -> str:
    edge = route.edge
    name = f"From {route.source.node.label} to {route.target.node.label}"
    if edge.label:
        name += f": {edge.label}"
    if paths:
        style, arrow = _path_style(edge, paths), draw_path_arrow(route.points)
        if on_path := path_name(edge.path, paths):
            name += f" ({on_path})"
    else:
        style, arrow = _edge_style(edge)[0], draw_arrow(route.points)
    return f'<g class="{style}"{ends}><title>{html.escape(clean_text(name))}</title>{arrow}</g>'


def note_is_drawn(diagram: FlowchartDiagram) -> bool:
    """Whether the drawing itself has all of the note, as it does if there are no nodes."""
    whole = fit_text(diagram.note, _NOTE_WIDTH, 12) == escape_text(diagram.note)
    return not diagram.nodes and whole


def _node_kind(node: FlowNode) -> str:
    return node.kind if node.kind in _NODE_STYLES else "step"


def _edge_style(edge: FlowEdge) -> tuple[str, str]:
    return _EDGE_STYLES.get(edge.kind, _EDGE_STYLES["branch"])


def _path_style(edge: FlowEdge, paths: Sequence[FlowPath]) -> str:
    return path_style(edge.path, paths, is_danger=edge.kind == "stop")


def _outline(kind: str, x: float, y: float, width: float, height: float) -> str:
    """The shape of a kind of node around its center ``x`` and ``y``."""
    left, top = x - width / 2, y - height / 2
    if kind == "decision":
        points = ((x, top), (left + width, y), (x, top + height), (left, y))
        return (
            '<polygon class="d-box" points="'
            + " ".join(f"{num(a)},{num(b)}" for a, b in points)
            + '"/>'
        )
    rounded = "" if kind == "step" else f' rx="{num(height / 2)}"'
    return (
        f'<rect class="d-box" x="{num(left)}" y="{num(top)}" width="{num(width)}" '
        f'height="{num(height)}"{rounded}/>'
    )


def _wrap(
    text: str, width: float, size: float, at_most: int, mark: str = ""
) -> tuple[list[str], bool]:
    """``text`` as up to ``at_most`` lines of escaped markup, and whether all of it fits.

    A word that is too long for any line, as a file name can be, goes on in the next line.
    ``mark`` comes after the last word and is never cut off.
    """

    def fits(line: str) -> bool:
        return text_width(line, size) <= width

    lines: list[str] = []
    words = clean_text(text).split()
    if words:
        words[-1] += mark
    while words and len(lines) < at_most - 1:
        line = ""
        while words and fits(f"{line} {words[0]}".strip()):
            line = f"{line} {words.pop(0)}".strip()
        if words and not fits(words[0]):
            start = f"{line} " if line else ""

            def _fits_prefix(count: int, prefix: str = start, word: str = words[0]) -> bool:
                return fits(prefix + word[:count])

            most = highest(len(words[0]) - 1, _fits_prefix)
            count = _break_place(words[0], most)
            # Not after a separator if only a later break leaves a rest that fits.
            if not fits(" ".join(words)[count:]) and fits(" ".join(words)[most:]):
                count = most
            line = (start + words[0][:count]).strip()
            words[0] = words[0][count:]
        if not line:  # no room for a single character
            break
        lines.append(html.escape(line))
    if not words:
        return lines, True
    rest = " ".join(words)
    if fits(rest):
        return [*lines, html.escape(rest)], True
    return [*lines, fit_text(rest.removesuffix(mark), width, size, mark)], False


def _break_place(word: str, most: int) -> int:
    """Where to break ``word``: after its last separator up to ``most``, or else there."""
    return max((i for i in range(1, most + 1) if word[i - 1] in "/\\_-.:"), default=most)


def _text_lines(shape: _Shape) -> list[tuple[str, int, str]]:
    """Class, height and markup of each line of text in a shape.

    More lines leave less width in a diamond or an oval, so the fewest that hold all of
    the text are taken. If the label is too long in any case, the subtitle is still whole
    where it can be. Last comes the chart that the node opens.
    """
    node = shape.node
    counts = [(1, 1), (2, 1), (1, 2), (2, 2)] if node.subtitle else [(1, 0), (2, 0)]
    opened = [("d-sub", _SUB_LINE, f"See chart {shape.chart}")] if shape.chart else []
    best: list[tuple[str, int, str]] = []
    best_rank = (False, 0, 0)
    mark = BYPASS_MARK if can_be_bypassed(node.bypass) else ""
    for titles, subtitles in counts:
        width = 2 * (
            shape.reach((titles * _TITLE_LINE + subtitles * _SUB_LINE) / 2) - shape.padding
        )
        label, label_whole = _wrap(node.label, width, 15, titles, mark)
        subtitle, subtitle_whole = (
            _wrap(node.subtitle, width, 12, subtitles) if subtitles else ([], True)
        )
        lines = [("d-title", _TITLE_LINE, line) for line in label]
        lines += [("d-sub", _SUB_LINE, line) for line in subtitle]
        if label_whole and subtitle_whole:
            return lines + opened
        rank = (subtitle_whole, titles, 0 if subtitle_whole else subtitles)
        if rank > best_rank:
            best, best_rank = lines, rank
    return best + opened


def _shape_svg(shape: _Shape, number: int | None = None) -> str:
    """A node. With a ``number``, for the report, one that opens a chart is a link to it."""
    node, kind = shape.node, _node_kind(shape.node)
    lines = _text_lines(shape)
    name = ": ".join(text for text in (node.label, node.subtitle) if text)
    is_link = bool(shape.chart) and number is not None
    if is_link:
        name = escape_text(f"{name.rstrip('. ')}. See chart {shape.chart}")
        opening = (
            f'<a class="{_NODE_STYLES[kind]}" data-node="{number}" href="#chart-{shape.chart}" '
            f'aria-label="{name}"><title>{name}</title>'
        )
    else:
        # A second place to go to would be a control in another one.
        opening = open_node(_NODE_STYLES[kind], name, node.area, number)
    parts = [opening, _outline(kind, shape.x, shape.y, _WIDTH, shape.height)]
    left, top = shape.x - _WIDTH / 2, shape.y - shape.height / 2
    if shape.chart:
        start = _INSET + (_STRIP if shape.strip else 0)
        parts.append(
            f'<rect class="{f"d-outline {shape.outline}".strip()}" x="{num(left + start)}" '
            f'y="{num(top + _INSET)}" width="{num(_WIDTH - start - _INSET)}" '
            f'height="{num(shape.height - 2 * _INSET)}"/>'
        )
    if shape.strip:
        parts.append(
            f'<rect class="d-strip {shape.strip}" x="{num(left)}" y="{num(top)}" '
            f'width="{_STRIP}" height="{num(shape.height)}"/>'
        )
    y = shape.y - sum(height for _, height, _ in lines) / 2
    for style, height, line in lines:
        y += height
        parts.append(
            f'<text class="{style}" x="{num(shape.x)}" y="{num(y - 4)}" '
            f'text-anchor="middle">{line}</text>'
        )
    return "".join([*parts, "</a>" if is_link else "</g>"])
