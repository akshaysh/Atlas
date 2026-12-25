"""Draw the architecture of a repository as a left-to-right diagram: an HTML fragment.

``build_architecture_diagram`` decides what the diagram says, either from the blueprint
that a repository keeps in ``.atlas-arch.json`` or from its graph and map, and
``render_architecture_panel`` draws it. The look comes from the CSS variables of a design
profile, which this module never sees.

Blueprints, names and roles come from the analyzed repository and are therefore
untrusted: each text is escaped where it is written into the markup, and a kind only ever
selects one of the styles that are known here.

The gap before each column has a lane for every line that turns in it and, right of the lanes,
room for the labels. A line between two columns that are not neighbours passes below all of
them on a track of its own. A line back to an earlier column leaves on the left and arrives on
the right, so it never wraps around a box. Where lines cross, some of those long ones pass over
the columns instead, or turn beside their own column, if that leaves fewer crossings.
"""

from __future__ import annotations

import html
import math
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
from itertools import combinations, pairwise

from atlas.analysis.models import Module, RepoGraph
from atlas.analysis.system_map import _ENTRY_POINTS, SystemMap, _is_test
from atlas.analysis.views import _locate_areas
from atlas.blueprint.spec import (
    ARCH_FILENAME,
    ArchEdge,
    ArchitectureDiagram,
    ArchNode,
    ArchZone,
    FlowPath,
    architecture_from_blueprint,
    can_be_bypassed,
)
from atlas.common.checks import as_object
from atlas.common.text import counted, escape_text
from atlas.output.geometry import crossings
from atlas.output.svg import (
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

_LAST_COLUMN = 3  # the highest that is worked out here
_MAX_SUBSYSTEMS = 4
_MAX_FOUNDATIONS = 3
_MAX_EXTERNALS = 2


# -- Automatic diagram -----------------------------------------------------

_LAYER_BADGES = {
    "entrypoint": "ENTRY",
    "controller": "API",
    "service": "SVC",
    "model": "MODEL",
    "storage": "STORE",
}
_ACTORS = {
    "http_route": ("HTTP clients", "HTTP", "route"),
    "cli_entrypoint": ("Command line", "CLI", "entrypoint"),
}


def build_architecture_diagram(
    graph: RepoGraph, system_map: SystemMap, *, arch_spec: dict | None = None
) -> ArchitectureDiagram:
    """The diagram of a blueprint with ``nodes``, or else one of the graph and its map.

    The automatic diagram has at most four columns: where the code is entered, its core,
    the other areas, and what they stand on together with third-party packages. Areas
    that find no room are counted in one box. Every arrow is backed by the graph, but
    only the strongest one into each box is drawn. Raises ``ValueError`` for an invalid
    blueprint.
    """
    if arch_spec is not None and "nodes" in as_object(arch_spec, ARCH_FILENAME):
        return architecture_from_blueprint(arch_spec)
    return _automatic(graph, system_map)


def _automatic(graph: RepoGraph, system_map: SystemMap) -> ArchitectureDiagram:
    areas = {area.name: area for area in system_map.areas}
    if not areas:
        return ArchitectureDiagram((), (), ())
    try:
        area_of = _locate_areas(graph, system_map)
    except ValueError:  # the map is of another graph, so only the map itself can be used
        area_of = {}
    modules: dict[str, list[Module]] = defaultdict(list)
    for module in graph.modules:
        if module.name in area_of:
            modules[area_of[module.name]].append(module)
    layers = {name: _main_layer(modules[name]) for name in areas}
    imports = {(c.source, c.target): c.imports for c in system_map.connections}
    flows = [flow for flow in graph.flows if flow.module in area_of]

    base = [name for name in areas if name in system_map.foundations or layers[name] == "storage"]
    ranked = [name for name in areas if name not in base]
    if not ranked:  # everything is storage
        base, ranked = [], list(areas)
    entry = _entry_area(
        ranked, system_map, imports, Counter(area_of[flow.module] for flow in flows)
    )
    if system_map.focus in ranked:
        core = system_map.focus
    else:
        # The area that brings the most others together.
        core = max(
            (name for name in ranked if name != entry),
            key=lambda name: (
                sum(source == name for source, _ in imports),
                sum(count for pair, count in imports.items() if name in pair),
                areas[name].line_count,
            ),
        )
    others = [name for name in ranked if name not in (entry, core)]

    nodes: list[ArchNode] = []
    zones: list[ArchZone] = []
    node_of: dict[str, str] = {}  # area to node

    def add(name: str, kind: str, badge: str, column: int, zone: str = "") -> None:
        area = areas[name]
        node_of[name] = f"area:{name}"
        nodes.append(
            ArchNode(
                node_of[name],
                name,
                area.role or _size([area]),
                badge,
                kind,
                zone,
                area=name,
                column=column,
            )
        )

    def add_zone(
        names: list[str], at_most: int, zone: ArchZone, kind: str, badge: str, column: int
    ) -> None:
        if not names:
            return
        zones.append(zone)
        weight = {name: sum(n for pair, n in imports.items() if name in pair) for name in names}
        by_weight = sorted(names, key=lambda name: (-weight[name], name))
        shown = by_weight if len(names) <= at_most else by_weight[: at_most - 1]
        for name in names:
            if name in shown:
                add(name, kind, badge or _LAYER_BADGES.get(layers[name], "AREA"), column, zone.id)
        rest = [name for name in names if name not in shown]
        if rest:
            node_id = f"more:{zone.id}"
            node_of.update(dict.fromkeys(rest, node_id))
            nodes.append(
                ArchNode(
                    node_id,
                    f"{len(rest)} more areas",
                    ", ".join(rest),
                    f"+{len(rest)}",
                    kind,
                    zone.id,
                    column=column,
                )
            )

    edges: list[ArchEdge] = []
    if entry is not None:
        add(entry, "entry", "ENTRY", 0)
    else:
        for kind, (title, badge, noun) in _ACTORS.items():
            count = sum(flow.kind == kind for flow in flows)
            if count:
                nodes.append(
                    ArchNode(
                        f"actor:{kind}", title, counted(count, noun), badge, "external", column=0
                    )
                )
    add(core, "focal", "CORE", 1)
    add_zone(others, _MAX_SUBSYSTEMS, ArchZone("subsystems", "Subsystems"), "service", "", 2)
    add_zone(base, _MAX_FOUNDATIONS, ArchZone("foundations", "Foundations"), "store", "", 3)

    if entry is None:
        for kind, (_, _, noun) in _ACTORS.items():
            entered = Counter(node_of[area_of[flow.module]] for flow in flows if flow.kind == kind)
            # The areas that are entered most often, the first ones on a tie.
            edges += [
                ArchEdge(f"actor:{kind}", target, counted(count, noun))
                for target, count in entered.most_common(2)
            ]

    between: Counter[tuple[str, str]] = Counter()
    for (source, target), count in imports.items():
        if node_of[source] != node_of[target]:
            between[node_of[source], node_of[target]] += count
    edges += [
        ArchEdge(source, target, counted(count, "import"))
        for (source, target), count in _strongest(between, nodes)
    ]

    if modules:
        externals = _externals(graph, modules)
        if externals:
            zones.append(ArchZone("external", "Third-party packages"))
        for title, users in externals:
            node_id = f"package:{title}"
            told = f"Imported by {counted(users.total(), 'file')}"
            nodes.append(ArchNode(node_id, title, told, "EXT", "external", "external", column=3))
            area, count = min(users.items(), key=lambda item: (-item[1], item[0]))
            edges.append(ArchEdge(node_of[area], node_id, counted(count, "file"), "secondary"))

    # A step is a column, as nothing says in which order the areas of one column run.
    first = min(node.column for node in nodes if node.column is not None)
    nodes = [
        (
            node
            if node.kind == "external" or node.column is None
            else ArchNode(**{**vars(node), "step": f"{node.column - first + 1:02d}"})
        )
        for node in nodes
    ]
    return ArchitectureDiagram(tuple(nodes), tuple(edges), tuple(zones))


def _size(areas: Iterable) -> str:
    areas = list(areas)
    return (
        f"{counted(sum(a.file_count for a in areas), 'file')}, "
        f"{counted(sum(a.line_count for a in areas), 'line')}"
    )


def _main_layer(modules: list[Module]) -> str:
    """The layer of more than half of ``modules``, not counting ``__init__.py`` files."""
    layers = Counter(
        module.layer for module in modules if module.path.rpartition("/")[2] != "__init__.py"
    )
    layer, count = max(layers.items(), key=lambda item: item[1], default=("other", 0))
    return layer if 2 * count > layers.total() else "other"


def _entry_area(
    ranked: list[str],
    system_map: SystemMap,
    imports: dict[tuple[str, str], int],
    flows: Counter[str],
) -> str | None:
    """The area where the code is entered, unless it is the only one or the focus."""
    if len(ranked) < 2:
        return None
    candidates = [name for name in ranked if name != system_map.focus]
    if _ENTRY_POINTS in candidates:
        return _ENTRY_POINTS
    entered = [name for name in candidates if flows[name]]
    if entered:
        return max(entered, key=lambda name: flows[name])
    if flows:
        return None
    # Without entrypoints, an area that uses others and that none of them uses.
    sources, targets = {s for s, _ in imports}, {t for _, t in imports}
    return next((name for name in candidates if name in sources - targets), None)


def _strongest(
    between: Counter[tuple[str, str]], nodes: list[ArchNode]
) -> list[tuple[tuple[str, str], int]]:
    """The strongest connection into each node, and one for each node without any."""
    columns = {node.id: node.column for node in nodes}
    kept: dict[tuple[str, str], int] = {}

    col_of: dict[str, int] = {name: col for name, col in columns.items() if col is not None}

    def keep(pairs: list[tuple[str, str]]) -> None:
        if pairs:
            # One from the column before is the easiest to follow.
            best = min(
                pairs,
                key=lambda pair: (col_of[pair[1]] - col_of[pair[0]] != 1, -between[pair], pair),
            )
            kept[best] = between[best]

    for name in col_of:
        keep([pair for pair in between if pair[1] == name and col_of[pair[0]] < col_of[name]])
    for name in col_of:
        if not any(name in pair for pair in kept):
            keep([pair for pair in between if name in pair])
    return list(kept.items())


def _externals(
    graph: RepoGraph, modules: dict[str, list[Module]]
) -> list[tuple[str, Counter[str]]]:
    """Title of one or more packages, and the number of files in each area that import them."""
    own = {module.name.partition(".")[0] for module in graph.modules}
    users: dict[str, set[tuple[str, str]]] = defaultdict(set)  # package to area and file
    for area, members in modules.items():
        for module in members:
            if _is_test(module.path):
                continue
            for package in module.external_imports:
                if package not in sys.stdlib_module_names and package not in own:
                    users[package].add((area, module.path))
    names = sorted(users, key=lambda package: (-len(users[package]), package))
    shown = names if len(names) <= _MAX_EXTERNALS else names[: _MAX_EXTERNALS - 1]
    groups = [(name, [name]) for name in shown]
    if len(shown) < len(names):
        rest = names[len(shown) :]
        groups.append((f"{len(rest)} more packages", rest))
    return [
        (
            title,
            Counter(area for area, _ in set().union(*(users[name] for name in members))),
        )
        for title, members in groups
    ]


# -- Layout ----------------------------------------------------------------

_MARGIN = 40
_NODE_WIDTH, _NODE_HEIGHT = 208, 88
_ROW_GAP, _LINKED_ROW_GAP = 24, 60  # the latter has an arrow with a label in it
_BAND_GAP = 28
_ZONE_SIDE, _ZONE_TOP, _ZONE_BOTTOM = 16, 32, 16
_PORT_GAP = 20  # between two lines at one side of a node, so that their pills fit
_NUDGE = 8
_LANE = 12
_BEFORE_TRACKS = 24  # between the boxes and the nearest line that goes around them
_MAX_TRIES = 600  # to find ways with fewer crossings, of a few milliseconds each
_BEFORE_LANES, _AFTER_PILLS = 28, 32
_MIN_GAP = 88
_PILL_TEXT = 144
_PAIR_OFFSET, _PAIR_TEXT = 60, 108  # of two lines side by side between two boxes


@dataclass
class _Box:
    node: ArchNode
    column: int
    height: int = _NODE_HEIGHT
    x: float = 0
    y: float = 0
    left: list[_Route] = field(default_factory=list)  # lines at this side
    right: list[_Route] = field(default_factory=list)

    @property
    def center(self) -> float:
        return self.y + self.height / 2


@dataclass(eq=False)
class _Route:
    edge: ArchEdge
    source: _Box
    target: _Box
    label: str
    upright: int | None = None  # offset from the center, if it links two boxes of a stack
    start: float = 0  # y where it leaves
    end: float = 0  # y where it arrives
    number: int = 0  # of the edge
    beside: bool = False  # it goes to a box of its own column in the gap before that
    above: bool = False  # it goes around over the columns, and not below them
    track: float | None = None  # y over or below the columns, if it has to go around them
    lanes: dict[int, float] = field(default_factory=dict)  # gap to x

    @property
    def around(self) -> bool:
        return (
            self.upright is None
            and not self.beside
            and abs(self.target.column - self.source.column) != 1
        )

    @property
    def back(self) -> bool:
        return self.target.column < self.source.column

    @property
    def ends(self) -> tuple[_Box, _Box]:
        """The box that it touches on its right side, and the one on its left side."""
        return (self.target, self.source) if self.back else (self.source, self.target)

    def heights(self, gap: int) -> tuple[float | None, float | None]:
        """The y at the box on the left of a gap and at the one on its right, if any.

        Not for a line beside its column, which has two on the right.
        """
        left, right = self.ends
        out, into = (self.end, self.start) if self.back else (self.start, self.end)
        return (out if left.column + 1 == gap else None, into if right.column == gap else None)


def _columns(diagram: ArchitectureDiagram) -> dict[str, int]:
    """The column of each node, without empty ones in between."""
    given = {node.id: node.column for node in diagram.nodes if node.column is not None}
    columns = {node.id: given.get(node.id, 0) for node in diagram.nodes}
    last = max(_LAST_COLUMN, *given.values()) if given else _LAST_COLUMN
    forward = _without_cycles(list(columns), [(e.source, e.target) for e in diagram.edges])
    has_out = {source for source, _ in forward}
    has_in = {target for _, target in forward}
    for _ in range(last):
        for source, target in forward:
            if target not in given:
                columns[target] = max(columns[target], min(columns[source] + 1, last))
    for node in diagram.nodes:
        if node.id not in given and node.id in has_in and node.id not in has_out:
            if node.kind in ("store", "external"):
                columns[node.id] = max(
                    columns[node.id], min(last, max(columns.values(), default=0))
                )
    places = {column: index for index, column in enumerate(sorted(set(columns.values())))}
    return {name: places[column] for name, column in columns.items()}


def _without_cycles(names: list[str], pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """``pairs`` without those that lead back to where a walk through them came from."""
    following: dict[str, list[str]] = {name: [] for name in names}
    for source, target in pairs:
        if source in following and target in following:
            following[source].append(target)
    entered = {target for _, target in pairs}
    kept, state = [], dict.fromkeys(names, "new")
    for root in sorted(names, key=lambda name: name in entered):
        if state[root] != "new":
            continue
        state[root] = "open"
        stack = [(root, iter(following[root]))]
        while stack:
            name, targets = stack[-1]
            nxt = next(targets, None)
            if nxt is None:
                state[name] = "done"
                stack.pop()
            elif state[nxt] != "open":
                kept.append((name, nxt))
                if state[nxt] == "new":
                    state[nxt] = "open"
                    stack.append((nxt, iter(following[nxt])))
    return kept


@dataclass
class _Layout:
    width: float
    height: float
    boxes: list[_Box]
    routes: list[_Route]
    frames: list[tuple[str, float, float, float, float]]  # label, x, y, width, height


@dataclass(frozen=True)
class _Ways:
    """What is free to choose for lines that do not lead to the next column, by edge number."""

    order: tuple[int, ...]  # of those that go around, the nearest to the boxes first
    above: frozenset[int] = frozenset()
    beside: frozenset[int] = frozenset()


def _place(diagram: ArchitectureDiagram) -> _Layout:
    return _placed(diagram, _best_ways(diagram))


@lru_cache(maxsize=32)
def _best_ways(diagram: ArchitectureDiagram) -> _Ways:
    """The ways with the fewest crossings that small changes lead to.

    The boxes stay where the author put them. Without fewer crossings, nothing changes: all
    lines go around below the boxes, in the order of the edges.
    """
    best = first = _Ways(tuple(range(len(diagram.edges))))
    layout = _placed(diagram, first)
    lowest = before = _tangle(layout)
    tries = 0
    improved = lowest[:2] > (0, 0)
    while improved and tries < _MAX_TRIES:
        improved = False
        for ways in _changes(best, layout.routes):
            tries += 1
            changed = _placed(diagram, ways)
            tangle = _tangle(changed)
            if tangle < lowest:
                best, lowest, layout, improved = ways, tangle, changed, True
                break
            if tries >= _MAX_TRIES:
                break
    return best if lowest[:2] < before[:2] else first


def _changes(ways: _Ways, routes: list[_Route]) -> Iterator[_Ways]:
    free = [r for r in routes if r.around or r.beside]
    for route in free:
        if route.source.column == route.target.column:
            yield replace(ways, beside=ways.beside ^ {route.number})
        if route.around:
            yield replace(ways, above=ways.above ^ {route.number})
    for one, other in combinations((r.number for r in free if r.around), 2):
        swap = {one: other, other: one}
        yield replace(ways, order=tuple(swap.get(number, number) for number in ways.order))


def _tangle(layout: _Layout) -> tuple[int, int, float]:
    """How often lines run on top of each other and cross, and how long they are together."""
    ways = [_way(route) for route in layout.routes]
    pairs = list(combinations(ways, 2))
    return (
        sum(_share_a_part(one, other) for one, other in pairs),
        sum(crossings(one, other) for one, other in pairs),
        round(sum(math.dist(a, b) for way in ways for a, b in pairwise(way)), 1),
    )


def _share_a_part(one: list[tuple[float, float]], other: list[tuple[float, float]]) -> bool:
    """Whether two lines of level and upright parts run on top of each other."""
    return any(
        a[axis] == b[axis] == c[axis] == d[axis]
        and min(max(a[1 - axis], b[1 - axis]), max(c[1 - axis], d[1 - axis]))
        > max(min(a[1 - axis], b[1 - axis]), min(c[1 - axis], d[1 - axis]))
        for a, b in pairwise(one)
        for c, d in pairwise(other)
        for axis in (0, 1)
    )


def _placed(diagram: ArchitectureDiagram, ways: _Ways) -> _Layout:
    columns = _columns(diagram)
    boxes = {node.id: _Box(node, columns[node.id]) for node in diagram.nodes}
    count = max(columns.values()) + 1

    # Boxes of one zone and column stand in one stack.
    stacks: dict[tuple[str, int], list[_Box]] = defaultdict(list)
    for box in boxes.values():
        stacks[box.node.zone, box.column].append(box)
    routes = _routes(diagram, boxes, stacks, ways)
    for box in boxes.values():
        ports = max(len(box.left), len(box.right))
        box.height = max(_NODE_HEIGHT, ports * _PORT_GAP + 16)

    linked = {
        frozenset((r.source.node.id, r.target.node.id)) for r in routes if r.upright is not None
    }
    frames, height = _stack(stacks, linked, count)
    around = sorted((r for r in routes if r.around), key=lambda r: ways.order.index(r.number))
    over = [route for route in around if route.above]
    below = [route for route in around if not route.above]
    if over:
        down = _BEFORE_TRACKS + (len(over) - 1) * _LANE
        for box in boxes.values():
            box.y += down
        frames = [(zone, top + down, bottom + down) for zone, top, bottom in frames]
        height += down
    for index, route in enumerate(reversed(over)):
        route.track = _MARGIN + index * _LANE
    for index, route in enumerate(below):
        route.track = height + _BEFORE_TRACKS + index * _LANE
    if below:
        height += _BEFORE_TRACKS + (len(below) - 1) * _LANE
    _set_ports(boxes.values())

    # A gap before each column, and one after the last.
    turning: list[list[_Route]] = [[] for _ in range(count + 1)]
    for route in routes:
        if route.upright is None:
            left, right = route.ends
            if not route.beside:
                turning[left.column + 1].append(route)
            if route.around or route.beside:
                turning[right.column].append(route)

    x: float = _MARGIN
    for gap, lines in enumerate(turning):
        lines = _lane_order(gap, lines)
        for index, route in enumerate(lines):
            route.lanes[gap] = x + _BEFORE_LANES + index * _LANE
        if lines or 0 < gap < count:
            pills = max((pill_width(r.label) for r in lines if r.ends[1].column == gap), default=0)
            needed = _BEFORE_LANES + len(lines) * _LANE + pills + _AFTER_PILLS
            x += max(_MIN_GAP, needed) if gap < count else _BEFORE_LANES + len(lines) * _LANE
        if gap < count:
            for box in boxes.values():
                if box.column == gap:
                    box.x = x
            x += _NODE_WIDTH

    drawn = []
    labels = {zone.id: zone.label for zone in diagram.zones}
    for zone, top, bottom in frames:
        members = [box.x for box in boxes.values() if box.node.zone == zone]
        drawn.append(
            (
                labels.get(zone, zone),
                min(members) - _ZONE_SIDE,
                top,
                max(members) - min(members) + _NODE_WIDTH + 2 * _ZONE_SIDE,
                bottom - top,
            )
        )
    return _Layout(x + _MARGIN, height + _MARGIN, list(boxes.values()), routes, drawn)


def _routes(
    diagram: ArchitectureDiagram,
    boxes: dict[str, _Box],
    stacks: dict[tuple[str, int], list[_Box]],
    ways: _Ways,
) -> list[_Route]:
    routes = []
    upright: Counter[frozenset[str]] = Counter()
    pairs = Counter(frozenset((edge.source, edge.target)) for edge in diagram.edges)
    for number, edge in enumerate(diagram.edges):
        if edge.source not in boxes or edge.target not in boxes or edge.source == edge.target:
            continue
        source, target = boxes[edge.source], boxes[edge.target]
        pair = frozenset((edge.source, edge.target))
        stack = stacks[source.node.zone, source.column]
        if (
            target in stack
            and abs(stack.index(source) - stack.index(target)) == 1
            and upright[pair] < 2
        ):
            single = pairs[pair] == 1
            offset = 0 if single else (-_PAIR_OFFSET, _PAIR_OFFSET)[upright[pair]]
            upright[pair] += 1
            label = fit_mono(edge.label, _PILL_TEXT if single else _PAIR_TEXT)
            routes.append(_Route(edge, source, target, label, offset, number=number))
            continue
        route = _Route(edge, source, target, fit_mono(edge.label, _PILL_TEXT), number=number)
        route.beside = number in ways.beside
        route.above = number in ways.above
        left, right = route.ends
        (left.left if route.beside else left.right).append(route)
        right.left.append(route)
        routes.append(route)
    return routes


def _stack(
    stacks: dict[tuple[str, int], list[_Box]], linked: set[frozenset[str]], count: int
) -> tuple[list[tuple[str, float, float]], float]:
    """Set the y of every box. Returns zone, top and bottom of each frame, and the bottom.

    Columns that share a zone have to agree on where it is, so they are placed together:
    each zone, and the boxes without one, gets a band of its own across all of them.
    """
    spans: dict[str, list[int]] = defaultdict(list)
    for zone, column in stacks:
        if zone:
            spans[zone].append(column)
    joined = [
        any(min(span) < column <= max(span) for span in spans.values()) for column in range(count)
    ]
    groups: list[list[int]] = []
    for column in range(count):
        if joined[column]:
            groups[-1].append(column)
        else:
            groups.append([column])

    def gaps(stack: list[_Box]) -> list[int]:
        return [
            _LINKED_ROW_GAP if frozenset((a.node.id, b.node.id)) in linked else _ROW_GAP
            for a, b in zip(stack, stack[1:], strict=False)
        ]

    def length(stack: list[_Box]) -> int:
        return sum(box.height for box in stack) + sum(gaps(stack))

    placed = []  # height of a group, and its bands
    for group in groups:
        bands = [
            (zone, [stacks[zone, column] for column in group if (zone, column) in stacks])
            for zone in dict.fromkeys(z for z, column in stacks if column in group)
        ]
        sizes = [
            max(map(length, members)) + (_ZONE_TOP + _ZONE_BOTTOM if zone else 0)
            for zone, members in bands
        ]
        placed.append((sum(sizes) + _BAND_GAP * (len(sizes) - 1), bands, sizes))

    tallest = max(size for size, _, _ in placed)
    frames = []
    for size, bands, sizes in placed:
        y = _MARGIN + (tallest - size) / 2
        for (zone, members), band in zip(bands, sizes, strict=False):
            if zone:
                frames.append((zone, y, y + band))
            top = y + (_ZONE_TOP if zone else 0)
            inner = band - (_ZONE_TOP + _ZONE_BOTTOM if zone else 0)
            for stack in members:
                box_y = top + (inner - length(stack)) / 2
                for box, gap in zip(stack, [*gaps(stack), 0], strict=False):
                    box.y = box_y
                    box_y += box.height + gap
            y += band + _BAND_GAP
    return frames, _MARGIN + tallest


def _set_ports(boxes: Iterable[_Box]) -> None:
    """Spread the lines at each side of a box in the order of where they lead."""
    for box in boxes:
        for side, is_right in ((box.left, False), (box.right, True)):
            side.sort(key=lambda route: _port_order(box, route, is_right))
            for index, route in enumerate(side):
                y = box.center + (index - (len(side) - 1) / 2) * _PORT_GAP
                if route.source is box:
                    route.start = y
                else:
                    route.end = y


def _port_order(box: _Box, route: _Route, is_right: bool) -> tuple[float, ...]:
    """What to sort the lines at one side of ``box`` by, from top to bottom.

    Over the columns, up beside this one, to the next column, down beside it, below them all.
    In each group, lines that turn the same way are nested in each other.
    """
    if route.beside:
        other = route.target if route.source is box else route.source
        way = -1 if other.center < box.center else 1
        return (2 + way, -way * abs(other.center - box.center), -way * route.number)
    left, right = route.ends
    if route.track is None:
        return (2, (right if is_right else left).center)
    if left.column + 1 < right.column:
        return (0, 1, route.track) if route.above else (4, 0, route.track)
    # It turns back below or over its own column.
    return (0, 0, -route.track) if route.above else (4, 1, -route.track)


def _lane_order(gap: int, routes: list[_Route]) -> list[_Route]:
    """Order the lanes of a gap from left to right, so that no two lines share a part.

    Where one line is at a box on the left at the height at which another is at one on the
    right, the first needs the lane further left. If two lines ask that of each other, one
    moves a bit lower on the left.
    """

    def on_left(route: _Route) -> float | None:
        return None if route.beside else route.heights(gap)[0]

    def on_right(route: _Route) -> tuple[float | None, ...]:
        return (route.start, route.end) if route.beside else route.heights(gap)[1:]

    def key(route: _Route) -> tuple:
        if route.beside:  # nearest to its column, and the shortest most of all
            return (2, -abs(route.end - route.start))
        # From left to right, whichever way the arrow points. Lines down: the lowest turns
        # first. Lines up: the highest does.
        pts = [route.track if y is None else y for y in route.heights(gap)]
        start = 0.0 if pts[0] is None else pts[0]
        end = 0.0 if pts[1] is None else pts[1]
        return (end > start, -start if end > start else start)

    waiting = sorted(routes, key=key)
    ordered: list[_Route] = []
    nudged: set[int] = set()
    while waiting:
        free = [
            route
            for route in waiting
            if not any(
                on_left(other) in on_right(route)
                for other in waiting
                if other is not route and on_left(other) is not None
            )
        ]
        if free:
            ordered.append(free[0])
            waiting.remove(free[0])
            continue
        stuck = next((r for r in waiting if on_left(r) is not None and id(r) not in nudged), None)
        if stuck is None:
            return ordered + waiting
        nudged.add(id(stuck))
        if stuck.back:
            stuck.end += _NUDGE
        else:
            stuck.start += _NUDGE
    return ordered


# -- Panel -----------------------------------------------------------------

# Class and legend for each of ARCH_NODE_KINDS and ARCH_EDGE_KINDS.
_NODE_STYLES = {
    "focal": ("d-focal", "Core"),
    "service": ("a-service", "Part of the system"),
    "entry": ("a-entry", "Entry"),
    "store": ("a-store", "Foundation or store"),
    "external": ("a-external", "Outside the repository"),
}
_NODE_ALIASES = {
    "core": "focal",
    "focus": "focal",
    "entrypoint": "entry",
    "foundation": "store",
    "storage": "store",
    "database": "store",
    "actor": "external",
}
_EDGE_STYLES = {
    "primary": ("d-primary", "Leads to"),
    "secondary": ("d-dashed", "Secondary"),
    "async": ("d-dashed d-change", "Asynchronous"),
    "change": ("d-change", "Change"),
    "danger": ("d-danger", "Risk"),
}
_AUTOMATIC_EDGES = {"primary": "Strongest use of each part", "secondary": "Main user of a package"}

_CSS = """
.canvas-card .a-zone { fill: var(--paper-alt); stroke: var(--rule-solid); stroke-width: 1;
  stroke-dasharray: 3 4; }
.canvas-card .a-zone-label { font: 600 11px var(--font-mono); letter-spacing: 0.08em;
  fill: var(--muted); }
.canvas-card .a-badge { fill: var(--paper); stroke: var(--rule-solid); stroke-width: 1; }
.canvas-card .a-entry .d-box { stroke: var(--ink); }
.canvas-card .a-store .d-box { fill: var(--paper-alt); stroke: var(--structure); }
.canvas-card .a-external .d-box { fill: var(--paper); stroke: var(--structure);
  stroke-dasharray: 5 4; }
"""


def _node_kind(node: ArchNode) -> str:
    kind = _NODE_ALIASES.get(node.kind, node.kind)
    return kind if kind in _NODE_STYLES else "service"


def _edge_kind(edge: ArchEdge) -> str:
    return edge.kind if edge.kind in _EDGE_STYLES else "primary"


def _path_style(edge: ArchEdge, paths: Sequence[FlowPath]) -> str:
    return path_style(edge.path, paths, is_danger=_edge_kind(edge) == "danger")


def architecture_legend(
    diagram: ArchitectureDiagram, paths: Sequence[FlowPath] = ()
) -> list[Swatch]:
    """The kinds of boxes and arrows that are drawn for ``diagram``.

    If the blueprint has ``paths``, the legend has those that occur instead of the arrows.
    """
    node_kinds = {_node_kind(node) for node in diagram.nodes}
    known = {node.id for node in diagram.nodes}
    edges = [
        edge
        for edge in diagram.edges
        if {edge.source, edge.target} <= known and edge.source != edge.target
    ]
    edge_kinds = {_edge_kind(edge) for edge in edges}
    swatches = [
        shape_swatch(style, '<rect class="d-box" x="1" y="1" width="22" height="12" rx="2"/>', text)
        for kind, (style, text) in _NODE_STYLES.items()
        if kind in node_kinds
    ]
    if any(node.zone for node in diagram.nodes):
        swatches.append(
            shape_swatch(
                "a-frame",
                '<rect class="a-zone" x="1" y="1" width="22" height="12" rx="2"/>',
                "Zone",
            )
        )
    if paths:
        styles = {_path_style(edge, paths) for edge in edges}
        # Unlike a stop of the flow, such an arrow can also be a risk that nothing stops.
        return swatches + path_swatches(
            styles, paths, "Risk or failure", has_open_head="async" in edge_kinds
        )
    for kind, (style, text) in _EDGE_STYLES.items():
        if kind in edge_kinds:
            if diagram.source == "automatic":
                text = _AUTOMATIC_EDGES.get(kind, text)
            swatches.append(line_swatch(style, text))
    return swatches


def render_architecture_panel(
    diagram: ArchitectureDiagram, paths: Sequence[FlowPath] = (), *, in_report: bool = False
) -> str:
    """``diagram`` as an HTML fragment with its own style sheet.

    It needs the CSS variables of a profile, see ``design.render_tokens_css``. A node of
    the repository with an area has its name in ``data-area``, as the cards of the map do.
    ``paths`` are those of the blueprint, see ``svg.paths_of``; with them, each arrow looks
    like its path. ``in_report`` adds what the script of the report needs.
    """
    if not diagram.nodes:
        return diagram_panel(
            _CSS,
            "Architecture",
            MIN_WIDTH,
            120,
            [
                '<text class="d-sub" x="600" y="64" text-anchor="middle">'
                "No Python files to show.</text>"
            ],
            "Legend",
            (),
        )
    layout = _place(diagram)
    parts = []
    for label, x, y, width, height in layout.frames:
        parts.append(
            f'<rect class="a-zone" x="{num(x)}" y="{num(y)}" width="{num(width)}" '
            f'height="{num(height)}" rx="4"/><text class="a-zone-label" '
            f'x="{num(x + _ZONE_SIDE)}" y="{num(y + 20)}">'
            f"{html.escape(fit_mono(label.upper(), _NODE_WIDTH * 0.85))}</text>"
        )
    numbers = {node.id: number for number, node in enumerate(diagram.nodes)} if in_report else {}
    parts += [_route_svg(route, paths, numbers) for route in layout.routes]
    parts += [_box_svg(box, numbers.get(box.node.id)) for box in layout.boxes]
    if paths:
        parts += [
            draw_origin(_way(route)[0], _path_style(route.edge, paths), _ends(route, numbers))
            for route in layout.routes
        ]

    # Wider than it is high, however many boxes stand in one column.
    height = layout.height
    shift = max(0, height * 1.25 - layout.width) / 2
    if shift:
        parts = [f'<g transform="translate({num(shift)} 0)">', *parts, "</g>"]
    return diagram_panel(
        _CSS + (PATH_CSS if paths else ""),
        "Architecture",
        layout.width + 2 * shift,
        height,
        parts,
        "Legend",
        architecture_legend(diagram, paths),
    )


def _ends(route: _Route, numbers: dict[str, int]) -> str:
    """See ``node_ends``. Nothing without ``numbers``."""
    if not numbers:
        return ""
    return node_ends(numbers[route.source.node.id], numbers[route.target.node.id])


def _way(route: _Route) -> list[tuple[float, float]]:
    """The points of a line from the box that it leaves to the one where it arrives."""
    source, target = route.source, route.target
    if route.upright is not None:
        x = source.x + _NODE_WIDTH / 2 + route.upright
        down = target.y > source.y
        return [
            (x, source.y + source.height if down else source.y),
            (x, target.y if down else target.y + target.height),
        ]
    if route.beside:
        x = route.lanes[source.column]
        return [
            (source.x, route.start),
            (x, route.start),
            (x, route.end),
            (target.x, route.end),
        ]
    left, right = route.ends
    out, into = (left.x + _NODE_WIDTH, left.column + 1), (right.x, right.column)
    (start_x, leaves), (end_x, arrives) = (into, out) if route.back else (out, into)
    first, last = route.lanes[leaves], route.lanes[arrives]
    points = [(start_x, route.start), (first, route.start)]
    if route.track is not None:
        points += [(first, route.track), (last, route.track)]
    return [*points, (last, route.end), (end_x, route.end)]


def _route_svg(route: _Route, paths: Sequence[FlowPath], numbers: dict[str, int]) -> str:
    source, target = route.source, route.target
    points = _way(route)
    if route.upright is not None:
        x, down = points[0][0], target.y > source.y
        # Beside the arrowhead, there is a bit more line before the label than after it.
        pill = draw_pill(route.label, x, (points[0][1] + points[1][1]) / 2 - (4 if down else -4))
    else:
        # The room for labels is on the right of a gap, where a line back begins.
        pill = draw_pill(
            route.label,
            route.ends[1].x - _AFTER_PILLS + 4 - pill_width(route.label) / 2,
            route.start if route.back else route.end,
        )
    kind = _edge_kind(route.edge)
    name = f"From {source.node.title} to {target.node.title}"
    if route.edge.label:
        name += f": {route.edge.label}"
    if paths:
        style = _path_style(route.edge, paths)
        arrow = draw_path_arrow(points, is_open=kind == "async")
        if on_path := path_name(route.edge.path, paths):
            name += f" ({on_path})"
    else:
        style, arrow = _EDGE_STYLES[kind][0], draw_arrow(points)
    return (
        f'<g class="{style}"{_ends(route, numbers)}><title>{escape_text(name)}</title>'
        f"{arrow}{pill}</g>"
    )


def _box_svg(box: _Box, number: int | None = None) -> str:
    node, x, y = box.node, box.x, box.y
    kind = _node_kind(node)
    inner = _NODE_WIDTH - 28
    top = y + (box.height - _NODE_HEIGHT) / 2  # of the text
    name = ": ".join(text for text in (node.title, node.subtitle) if text)
    mark = BYPASS_MARK if can_be_bypassed(node.bypass) else ""
    parts = [
        open_node(_NODE_STYLES[kind][0], name, "" if kind == "external" else node.area, number),
        f'<rect class="d-box" x="{num(x)}" y="{num(y)}" width="{_NODE_WIDTH}" '
        f'height="{box.height}" rx="4"/>',
    ]
    badge = fit_mono(node.badge, 100)
    if badge:
        width = pill_width(badge)
        parts.append(
            f'<rect class="a-badge" x="{num(x + 14)}" y="{num(top + 12)}" width="{width}" '
            f'height="16" rx="2"/><text class="d-mono" x="{num(x + 14 + width / 2)}" '
            f'y="{num(top + 24)}" text-anchor="middle">{html.escape(badge)}</text>'
        )
    if node.step:
        parts.append(
            f'<text class="d-mono" x="{num(x + _NODE_WIDTH - 14)}" '
            f'y="{num(top + 24)}" text-anchor="end">'
            f"{html.escape(fit_mono(node.step, 56))}</text>"
        )
    parts.append(
        f'<text class="d-title" x="{num(x + 14)}" y="{num(top + 51)}">'
        f"{fit_text(node.title, inner, 15, mark)}</text>"
    )
    if node.subtitle:
        parts.append(
            f'<text class="d-sub" x="{num(x + 14)}" y="{num(top + 71)}">'
            f"{fit_text(node.subtitle, inner, 12)}</text>"
        )
    return "".join([*parts, "</g>"])
