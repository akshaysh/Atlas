"""Draw the main route through a repository as a flowchart: an HTML fragment.

``build_flowchart`` takes the steps from the ``flow`` of a blueprint or from the main
route, and never makes up a step. ``render_flowchart_panel`` draws them: the shape of a
node says what it is, and the main route runs straight down with its branches beside it.

As in ``arch_view``, every text is untrusted and is escaped where it is written.

Nodes stand on a grid. A line that does not simply lead to its neighbour turns in the
gutters between the columns and in the channels between the rows, where it has a lane or
track of its own.
"""

from __future__ import annotations

import html
import math
from collections import defaultdict
from dataclasses import dataclass, field

from repo_atlas.arch_view import (
    _MAX_EDGES,
    _MAX_NODES,
    _MIN_WIDTH,
    ARCH_FILENAME,
    _arrow,
    _ends,
    _fit,
    _fit_mono,
    _items,
    _line_swatch,
    _new_id,
    _num,
    _open_node,
    _optional,
    _panel,
    _pill,
    _pill_width,
    _shape_swatch,
)
from repo_atlas.common.checks import SENTENCE_CHARS, as_object, as_text
from repo_atlas.common.text import clean_text, highest, text_width
from repo_atlas.views import MainRouteView

NODE_KINDS = ("start", "step", "decision", "end", "stop")
EDGE_KINDS = ("happy", "branch", "loop", "stop")


@dataclass(frozen=True)
class FlowNode:
    id: str
    label: str
    subtitle: str = ""
    kind: str = "step"  # one of NODE_KINDS
    area: str = ""  # the area of the map that a click opens


@dataclass(frozen=True)
class FlowEdge:
    source: str
    target: str
    label: str = ""
    kind: str = "branch"  # one of EDGE_KINDS


@dataclass(frozen=True)
class FlowchartDiagram:
    nodes: tuple[FlowNode, ...]
    edges: tuple[FlowEdge, ...]
    source: str = "automatic"  # automatic | story | blueprint
    note: str = ""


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
            return _from_blueprint(flow)
    return _from_route(main_route)


def _kind(item: dict, where: str, default: str, allowed: tuple[str, ...]) -> str:
    kind = item.get("kind", default)
    if kind not in allowed:
        raise ValueError(f"kind of {where} is unknown: {kind!r}; valid: {', '.join(allowed)}")
    return kind


def _from_blueprint(flow: dict) -> FlowchartDiagram:
    where = f"flow in {ARCH_FILENAME}"
    nodes: dict[str, FlowNode] = {}
    for item, label in _items(
        flow, "nodes", where, tuple(FlowNode.__dataclass_fields__), _MAX_NODES
    ):
        node_id = _new_id(item, label, nodes)
        nodes[node_id] = FlowNode(
            node_id,
            as_text(item.get("label"), f"label of {label}", SENTENCE_CHARS),
            _optional(item, "subtitle", label),
            _kind(item, label, "step", NODE_KINDS),
            _optional(item, "area", label),
        )
    if not nodes:
        raise ValueError(f"nodes of {where} must not be empty")
    edges = []
    for item, label in _items(
        flow, "edges", where, tuple(FlowEdge.__dataclass_fields__), _MAX_EDGES
    ):
        source, target = _ends(item, label, nodes)
        edges.append(
            FlowEdge(
                source,
                target,
                _optional(item, "label", label),
                _kind(item, label, "branch", EDGE_KINDS),
            )
        )
    return FlowchartDiagram(
        tuple(nodes.values()), tuple(edges), "blueprint", _optional(flow, "note", where)
    )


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
_MAX_COLUMNS = 4
_SLOTS = (14, 26)  # offsets of lines from the middle of a node's side
_LANE = 16
_TRACK = 12
_SIDE = 20  # between a node and the nearest lane; an arrowhead fits into it
_CHANNEL_TOP, _CHANNEL_BOTTOM = 32, 16  # of a channel: for labels, and for arrowheads
_PILL_TEXT = 110
_TITLE_LINE, _SUB_LINE = 18, 16
_PADDING = 8  # between text and the outline, at the corners of the text

Cell = tuple[int, int]  # row and column


@dataclass
class _Shape:
    node: FlowNode
    row: int
    column: int
    x: float = 0  # of the center
    y: float = 0

    @property
    def height(self) -> int:
        return _DECISION_HEIGHT if self.node.kind == "decision" else _HEIGHT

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
        _Route(edge, shapes[edge.source], shapes[edge.target], _fit_mono(edge.label, _PILL_TEXT))
        for edge in diagram.edges
        if edge.source in shapes and edge.target in shapes
    ]
    # Offsets in use, by row and gutter. Nodes on both sides of a gutter share them, so
    # that no line that leaves one lies on a line that arrives at the other.
    used: dict[Cell, set[float]] = defaultdict(set)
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

    def offset(shape: _Shape, gutter: int, up: bool) -> float:
        taken = used[shape.row, gutter]
        first, second = (-1, 1) if up else (1, -1)
        options = [0, *(sign * slot for sign in (first, second) for slot in _SLOTS)]
        # Lines only share an end where more meet than a node has room for.
        chosen = next((option for option in options if option not in taken), options[1])
        taken.add(chosen)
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
        route.start = offset(source, route.leaves, up)
        route.end = offset(target, route.arrives, not up)
    return routes


def _place(diagram: FlowchartDiagram) -> tuple[float, float, list[_Shape], list[_Route]]:
    """Width, height, and everything in its place."""
    cells = _grid(diagram)
    shapes = {node.id: _Shape(node, *cells[node.id]) for node in diagram.nodes}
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
            y += _CHANNEL_BOTTOM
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
            _pill_width(r.label)
            for r in routes
            if r.way == "level" and min(r.source.column, r.target.column) + 1 == gutter
        ]
        if lines or labels or 0 < gutter < columns:
            x += max([_SIDE, *(label + 12 for label in labels)])
            for route in lines:
                # A label is on the line's last lane, which is as wide as the label.
                label = _pill_width(route.label) if gutter == route.arrives else 0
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
        half = _pill_width(route.label) / 2 + 6
        # Always at the left end of the gutter, which is kept free of lanes.
        left = route.source if route.source.column < route.target.column else route.target
        return left.x + _WIDTH / 2 + half, y
    x, end = route.points[-2]
    start = route.points[-3][1]
    half = _pill_width(route.label) / 2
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


def render_flowchart_panel(diagram: FlowchartDiagram) -> str:
    """``diagram`` as an HTML fragment with its own style sheet.

    It needs the CSS variables of a profile, see ``design.render_tokens_css``. A node with
    an area has its name in ``data-area``, as the cards of the map do.
    """
    legend = "Legend · Shape carries type"
    if not diagram.nodes:
        note = diagram.note or "There are no steps to show."
        return _panel(
            _CSS,
            "Flowchart",
            _MIN_WIDTH,
            120,
            [
                '<text class="d-sub" x="600" y="64" text-anchor="middle">'
                f"{_fit(note, 880, 12)}</text>"
            ],
            legend,
            (),
        )
    width, height, shapes, routes = _place(diagram)
    parts = []
    for route in routes:
        name = f"From {route.source.node.label} to {route.target.node.label}"
        if route.edge.label:
            name += f": {route.edge.label}"
        parts.append(
            f'<g class="{_edge_style(route.edge)[0]}">'
            f"<title>{html.escape(clean_text(name))}</title>{_arrow(route.points)}</g>"
        )
    # Above all lines, as a line may have to pass close to the label of another.
    parts += [_pill(route.label, *_label_place(route, routes)) for route in routes]
    parts += map(_shape_svg, shapes)

    node_kinds = {_node_kind(node) for node in diagram.nodes}
    styles = {_edge_style(route.edge) for route in routes}
    swatches = [
        _shape_swatch(_NODE_STYLES[kind], _outline(kind, 12, 7, 22, 12), name)
        for kind, name in _NODE_NAMES.items()
        if kind in node_kinds
    ]
    swatches += [_line_swatch(*style) for style in _EDGE_STYLES.values() if style in styles]
    panel = _panel(_CSS, "Flowchart", width, height, parts, legend, swatches)
    if diagram.note:
        note = f'<p class="f-note">{html.escape(clean_text(diagram.note))}</p>'
        panel = panel.replace('<div class="legend-bar">', f'{note}\n<div class="legend-bar">', 1)
    return panel


def _node_kind(node: FlowNode) -> str:
    return node.kind if node.kind in _NODE_STYLES else "step"


def _edge_style(edge: FlowEdge) -> tuple[str, str]:
    return _EDGE_STYLES.get(edge.kind, _EDGE_STYLES["branch"])


def _outline(kind: str, x: float, y: float, width: float, height: float) -> str:
    """The shape of a kind of node around its center ``x`` and ``y``."""
    left, top = x - width / 2, y - height / 2
    if kind == "decision":
        points = ((x, top), (left + width, y), (x, top + height), (left, y))
        return (
            '<polygon class="d-box" points="'
            + " ".join(f"{_num(a)},{_num(b)}" for a, b in points)
            + '"/>'
        )
    rounded = "" if kind == "step" else f' rx="{_num(height / 2)}"'
    return (
        f'<rect class="d-box" x="{_num(left)}" y="{_num(top)}" width="{_num(width)}" '
        f'height="{_num(height)}"{rounded}/>'
    )


def _wrap(text: str, width: float, size: float, at_most: int) -> tuple[list[str], bool]:
    """``text`` as up to ``at_most`` lines of escaped markup, and whether all of it fits.

    A word that is too long for any line, as a file name can be, goes on in the next line.
    """

    def fits(line: str) -> bool:
        return text_width(line, size) <= width

    lines: list[str] = []
    words = clean_text(text).split()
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
    return [*lines, _fit(rest, width, size)], fits(rest)


def _break_place(word: str, most: int) -> int:
    """Where to break ``word``: after its last separator up to ``most``, or else there."""
    return max((i for i in range(1, most + 1) if word[i - 1] in "/\\_-.:"), default=most)


def _text_lines(shape: _Shape) -> list[tuple[str, int, str]]:
    """Class, height and markup of each line of text in a shape.

    More lines leave less width in a diamond or an oval, so the fewest that hold all of
    the text are taken. If the label is too long in any case, the subtitle is still whole
    where it can be.
    """
    node = shape.node
    counts = [(1, 1), (2, 1), (1, 2), (2, 2)] if node.subtitle else [(1, 0), (2, 0)]
    best: list[tuple[str, int, str]] = []
    best_rank = (False, 0, 0)
    for titles, subtitles in counts:
        width = 2 * (shape.reach((titles * _TITLE_LINE + subtitles * _SUB_LINE) / 2) - _PADDING)
        label, label_whole = _wrap(node.label, width, 15, titles)
        subtitle, subtitle_whole = (
            _wrap(node.subtitle, width, 12, subtitles) if subtitles else ([], True)
        )
        lines = [("d-title", _TITLE_LINE, line) for line in label]
        lines += [("d-sub", _SUB_LINE, line) for line in subtitle]
        if label_whole and subtitle_whole:
            return lines
        rank = (subtitle_whole, titles, 0 if subtitle_whole else subtitles)
        if rank > best_rank:
            best, best_rank = lines, rank
    return best


def _shape_svg(shape: _Shape) -> str:
    node, kind = shape.node, _node_kind(shape.node)
    lines = _text_lines(shape)
    name = ": ".join(text for text in (node.label, node.subtitle) if text)
    parts = [
        _open_node(_NODE_STYLES[kind], name, node.area),
        _outline(kind, shape.x, shape.y, _WIDTH, shape.height),
    ]
    y = shape.y - sum(height for _, height, _ in lines) / 2
    for style, height, line in lines:
        y += height
        parts.append(
            f'<text class="{style}" x="{_num(shape.x)}" y="{_num(y - 4)}" '
            f'text-anchor="middle">{line}</text>'
        )
    return "".join([*parts, "</g>"])
