"""Draw the state machine of a blueprint: its states, and what moves it from one to another.

``build_state_machine_diagram`` takes the diagram from the blueprint, and
``render_state_machine_panel`` draws it as an HTML fragment. As in ``flow_view``, every text is
untrusted and is escaped where it is written.

States stand on the grid of the swimlane, whose lanes are not shown here. Strips are then put
into that grid beside the states, with room for the start, the ends and the loops, so that
these never meet an arrow or a label of the grid.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import replace

from atlas.blueprint.spec import (
    StateMachineDiagram,
    StateTransition,
    SwimlaneDiagram,
    SwimlaneEdge,
    SwimlaneLane,
    SwimlaneStep,
    state_machine_from_blueprint,
)
from atlas.common.text import clean_text, escape_text, text_width, wrap_text
from atlas.output.svg import (
    Point,
    Swatch,
    diagram_panel,
    draw_arrow,
    draw_pill,
    fit_mono,
    line_swatch,
    node_ends,
    num,
    pill_width,
    shape_swatch,
)
from atlas.output.swimlane_view import (
    EYEBROW_CSS,
    _forward,
    _Layout,
    _ranks,
    _Route,
    box_swatches,
    draw_box,
    with_note,
)


def build_state_machine_diagram(arch_spec: dict | None) -> StateMachineDiagram | None:
    """The state machine of a blueprint, or None if it has none.

    Raises ``ValueError`` if the blueprint has one that is not valid.
    """
    if arch_spec is None or "state_machine" not in arch_spec:
        return None
    return state_machine_from_blueprint(arch_spec["state_machine"])


# -- Layout ----------------------------------------------------------------

_MARGIN = 32
_RADIUS = 8  # of the corners of a state
_START, _END, _END_CORE = 6, 8, 5  # the radius of each dot
_DOT_STRIP, _DOT_AT = 44, 34  # beside a state, and how far from it the center of its dot is
_DOT_SLOTS = (0, -0.4, 0.4, -0.8, 0.8)  # as parts of half of the side of a state
_DOT_CLEAR = 16  # from the center of a dot to the next arrow, if there is room
_LABEL_TEXT = {"lr": 180, "td": 240}
_LOOP_TEXT = 168  # so that the label of a loop is no wider than its state
_LOOP_RISE, _LOOP_STEP = 30, 22  # the height of the first loop, and how much higher each next is
_LOOP_HALF = 16  # half of the width of the first loop
_LOOP_TOP = 16  # from the highest loop to what is above it
_LOOP_SPREAD = {"lr": 60, "td": 12}  # how much wider the last loop can be than the first
_LOOP_SIDE = 64  # from the middle of a state to its loops where arrows arrive beside them
_LABEL_GAP = 8
_NOTE_WIDTH, _NOTE_LINE = 640, 18


def transition_label(transition: StateTransition) -> str:
    """``event [guard] / action`` without the parts that are empty."""
    event, guard, action = map(clean_text, (transition.event, transition.guard, transition.action))
    parts = (event, f"[{guard}]" if guard else "", f"/ {action}" if action else "")
    return " ".join(part for part in parts if part)


def _on_grid(diagram: StateMachineDiagram, initial: str) -> SwimlaneDiagram:
    """The states as steps, each in the lane of one before it if that has room."""
    # The first state of the list comes first where all are in a cycle.
    states = sorted(diagram.states, key=lambda state: state.id != initial)
    steps = [
        SwimlaneStep(
            state.id, state.id, state.label, state.subtitle, state.area, state.kind == "focal"
        )
        for state in states
    ]
    edges = tuple(
        SwimlaneEdge(item.source, item.target, transition_label(item))
        for item in diagram.transitions
        if item.source != item.target
    )
    # With a lane for each state, the rank only depends on the arrows.
    apart = SwimlaneDiagram(
        tuple(SwimlaneLane(state.id, "") for state in states), tuple(steps), edges
    )
    ranks = _ranks(apart)
    before: dict[str, list[str]] = defaultdict(list)
    for source, target in _forward(apart):
        before[target].append(source)
    lanes: dict[str, int] = {}
    taken: set[tuple[int, int]] = set()
    for name in sorted(ranks, key=lambda name: ranks[name]):
        options = (*(lanes[source] for source in before[name]), *range(len(states)))
        lanes[name] = next(lane for lane in options if (lane, ranks[name]) not in taken)
        taken.add((lanes[name], ranks[name]))
    return SwimlaneDiagram(
        tuple(SwimlaneLane(str(lane), "") for lane in range(max(lanes.values()) + 1)),
        tuple(replace(step, lane=str(lanes[step.id])) for step in steps),
        edges,
        "horizontal" if diagram.direction == "lr" else "vertical",
    )


def _shifted(cuts: Iterable[tuple[float, float]]) -> Callable[[float], float]:
    """Where a coordinate is after each cut, a place and a width, has put a strip there."""
    known = list(cuts)
    return lambda value: value + sum(width for place, width in known if value > place)


class _StateLayout(_Layout):
    """The grid with strips for the dots and the loops. As there, ``u`` runs along the lanes."""

    def __init__(self, diagram: StateMachineDiagram) -> None:
        self.machine = diagram
        by_kind = {
            kind: [state.id for state in diagram.states if state.kind == kind]
            for kind in ("initial", "terminal")
        }
        self.initial = diagram.initial or next(iter(by_kind["initial"]), "")
        self.terminals = tuple(dict.fromkeys((*diagram.terminals, *by_kind["terminal"])))
        self.loops: dict[str, list[StateTransition]] = defaultdict(list)
        for item in diagram.transitions:
            if item.source == item.target:
                self.loops[item.source].append(item)
        super().__init__(_on_grid(diagram, self.initial))
        self._add_strips()

    def _routes(self) -> list[_Route]:
        routes = super()._routes()
        for route in routes:
            route.label = fit_mono(route.edge.label, _LABEL_TEXT[self.machine.direction])
        return routes

    def _met(self, name: str, side: int) -> list[float]:
        """Where arrows arrive at a state (-1) or leave it (1), from the middle of that side."""
        if side < 0:
            return [route.arrives for route in self.routes if route.edge.target == name]
        return [route.leaves for route in self.routes if route.edge.source == name]

    def _dot_slot(self, name: str, side: int) -> float:
        met = self._met(name, side)

        def clear(slot: float) -> float:
            return min([_DOT_CLEAR, *(abs(slot - other) for other in met)])

        slots = [slot * self.across / 2 for slot in _DOT_SLOTS]
        if self.is_vertical and side < 0 and name in self.loops:
            slots = [slot for slot in slots if slot < _LOOP_SIDE - _LOOP_HALF]
        return max(slots, key=clear)

    def loop_label(self, name: str, transition: StateTransition) -> tuple[str, float]:
        """The label of a loop, and its center from the middle of the state."""
        label = fit_mono(transition_label(transition), _LOOP_TEXT)
        if not self.is_vertical:
            return label, 0
        met = self._met(name, -1) + ([self._dot_slot(name, -1)] if name == self.initial else [])
        left = max([-self.across / 2, *(v for v in met if v < _LOOP_SIDE)]) + _LABEL_GAP
        # It has to be on its loop, whatever arrives beside it.
        half = pill_width(label) / 2
        return label, max(_LOOP_SIDE, min(left, _LOOP_SIDE) + half)

    def _add_strips(self) -> None:
        """Move all that is beyond the side of a state away from it, where more has to fit."""
        ranks: dict[tuple[int, int], float] = defaultdict(float)  # rank and side
        lanes: dict[int, float] = defaultdict(float)
        for name, loops in self.loops.items():
            height = _LOOP_RISE + (len(loops) - 1) * _LOOP_STEP + _LOOP_TOP
            if not self.is_vertical:
                lanes[self.lanes[name]] = max(lanes[self.lanes[name]], height)
                continue
            ranks[self.ranks[name], -1] = max(ranks[self.ranks[name], -1], height)
            for loop in loops:
                label, center = self.loop_label(name, loop)
                beyond = center + pill_width(label) / 2 - self.across / 2
                lanes[self.lanes[name]] = max(lanes[self.lanes[name]], beyond)
        if self.initial:
            key = self.ranks[self.initial], -1
            ranks[key] = max(ranks[key], _DOT_STRIP)
        for name in self.terminals:
            ranks[self.ranks[name], 1] = _DOT_STRIP

        # The room for the headers of the lanes is not needed.
        cuts = [(-1.0, -self.header)]
        # Just beside a state, where nothing else is: only arrows that meet it pass there.
        cuts += [
            (self.rank_at[rank] + side * (self.along / 2 + 1), width)
            for (rank, side), width in ranks.items()
        ]
        # Between a state and the nearest line in a channel: above, or on the right if vertical.
        way = 1 if self.is_vertical else -1
        across = _shifted(
            (self.lane_at[lane] + way * (self.across / 2 + 7), width)
            for lane, width in lanes.items()
        )
        along = _shifted(cuts)
        for route in self.routes:
            route.points = [(along(u), across(v)) for u, v in route.points]
            route.label_at = along(route.label_at[0]), across(route.label_at[1])
        self.rank_at = [along(u) for u in self.rank_at]
        self.lane_at = [across(v) for v in self.lane_at]
        self.borders = [across(v) for v in self.borders]
        self.end = along(self.end)

    def dot(self, name: str, side: int) -> tuple[Point, list[Point]]:
        """The center of the dot before (-1) or after (1) a state, and the arrow between them."""
        u, v = self.center(name)
        v += self._dot_slot(name, side)
        edge = u + side * self.along / 2
        center = edge + side * _DOT_AT
        rim = center - side * (_START if side < 0 else _END)
        ends = [(rim, v), (edge, v)] if side < 0 else [(edge, v), (rim, v)]
        return self.point(center, v), [self.point(*end) for end in ends]


# -- Panel -----------------------------------------------------------------

# "dot" in a class tells ``layout_check`` that it is a mark and not a state. The accent is that
# of focal boxes, as --accent is the color of all lines in some profiles.
_CSS = (
    EYEBROW_CSS
    + """
.canvas-card .m-start-dot, .canvas-card .m-core-dot { fill: var(--ink); }
.canvas-card .m-end-dot { fill: var(--paper); stroke: var(--ink); stroke-width: 1.5; }
.canvas-card .m-focal .d-line { stroke: var(--focus-edge); }
.canvas-card .m-focal .d-head { fill: var(--focus-edge); }
"""
)
_STYLES = {False: ("m-normal", "Transition"), True: ("d-strong m-focal", "Focal transition")}


def render_state_machine_panel(diagram: StateMachineDiagram, *, in_report: bool = False) -> str:
    """``diagram`` as an HTML fragment with its own style sheet.

    It needs the CSS variables of a profile, see ``design.render_tokens_css``. A state with an
    area has its name in ``data-area``, as the cards of the map do. ``in_report`` adds what the
    script of the report needs.
    """
    layout = _StateLayout(diagram)
    numbers = {state.id: number for number, state in enumerate(diagram.states)}
    labels = {state.id: state.label for state in diagram.states}
    parts, pills = [], []

    def add(item: StateTransition, arrow: str, label: str, label_at: Point) -> None:
        name = f"From {labels[item.source]} to {labels[item.target]}"
        if text := transition_label(item):
            name += f": {text}"
        ends = node_ends(numbers[item.source], numbers[item.target]) if in_report else ""
        parts.append(
            f'<g class="{_STYLES[item.focal][0]}"{ends}>'
            f"<title>{escape_text(name)}</title>{arrow}</g>"
        )
        if pill := draw_pill(label, *label_at):
            pills.append(f"<g{ends}>{pill}</g>")

    between = (item for item in diagram.transitions if item.source != item.target)
    for item, route in zip(between, layout.routes, strict=True):
        arrow = draw_arrow([layout.point(*point) for point in route.points])
        add(item, arrow, route.label, layout.point(*route.label_at))
    for name, loops in layout.loops.items():
        for number, item in enumerate(loops):
            add(item, *_loop(layout, name, number))
    if layout.initial:
        parts.append(_dot_svg(layout, layout.initial, -1, f"Start: {labels[layout.initial]}"))
    parts += [_dot_svg(layout, name, 1, f"End: {labels[name]}") for name in layout.terminals]
    # Above all lines, as a line may have to pass behind the label of another.
    parts += pills
    for step in layout.diagram.steps:
        place = layout.point(*layout.center(step.id))
        box = draw_box(step, place, *layout.box, numbers[step.id] if in_report else None)
        parts.append(box.replace('class="d-box"', f'class="d-box" rx="{_RADIUS}"', 1))

    width, height = layout.point(layout.end + _MARGIN, layout.borders[-1] + _MARGIN)
    if diagram.global_note:
        width, height = _add_global_note(parts, diagram.global_note, width, height)
    legend = "Legend · Arrow carries event [guard] / action"
    panel = diagram_panel(_CSS, "State machine", width, height, parts, legend, _swatches(layout))
    return with_note(panel, diagram.note)


def _loop(layout: _StateLayout, name: str, number: int) -> tuple[str, str, Point]:
    """The arrow of a loop, its label and the center of that. Later loops are around earlier."""
    loops, direction = layout.loops[name], layout.machine.direction
    x, y = layout.point(*layout.center(name))
    y -= layout.box[1] / 2
    middle = x + _LOOP_SIDE if layout.is_vertical else x
    half = _LOOP_HALF + number * min(12, _LOOP_SPREAD[direction] / len(loops))
    rise = _LOOP_RISE + number * _LOOP_STEP
    left, right = num(middle - half), middle + half
    # A curve gets three quarters as high as its control points, from the height of its ends.
    control = num(y - 8 - (rise - 8) / 0.75)
    arrow = (
        f'<path class="d-line" d="M{left} {num(y)}L{left} {num(y - 8)}'
        f'C{left} {control} {num(right)} {control} {num(right)} {num(y - 8)}"/>'
        f'<path class="d-head" d="M{num(right)} {num(y)}L{num(right - 4)} {num(y - 8)}'
        f'L{num(right + 4)} {num(y - 8)}z"/>'
    )
    label, center = layout.loop_label(name, loops[number])
    return arrow, label, (x + center, y - rise)


def _dots(x: float, y: float, side: int) -> str:
    """The dot of the start (-1), or that of an end (1) with its ring."""
    place = f'cx="{num(x)}" cy="{num(y)}"'
    if side < 0:
        return f'<circle class="m-start-dot" {place} r="{_START}"/>'
    return (
        f'<circle class="m-end-dot" {place} r="{_END}"/>'
        f'<circle class="m-core-dot" {place} r="{_END_CORE}"/>'
    )


def _dot_svg(layout: _StateLayout, name: str, side: int, title: str) -> str:
    center, arrow = layout.dot(name, side)
    style = "m-start" if side < 0 else "m-end"
    return (
        f'<g class="{style}"><title>{escape_text(title)}</title>'
        f"{draw_arrow(arrow)}{_dots(*center, side)}</g>"
    )


def _add_global_note(
    parts: list[str], note: str, width: float, height: float
) -> tuple[float, float]:
    """Put the note on all states below them, and return the size of the drawing with it."""
    lines = wrap_text(note, _NOTE_WIDTH, 12)
    needed = max(text_width(line, 12) for line in [*lines, "x" * 12]) + 2 * _MARGIN
    if needed > width:
        parts[:] = [f'<g transform="translate({num((needed - width) / 2)} 0)">', *parts, "</g>"]
        width = needed
    texts = [("d-mono d-eyebrow", "ANY STATE"), *(("d-sub", escape_text(line)) for line in lines)]
    parts.append('<g class="m-global-note">')
    for number, (style, text) in enumerate(texts):
        y = height + number * _NOTE_LINE
        parts.append(f'<text class="{style}" x="{_MARGIN}" y="{num(y)}">{text}</text>')
    parts.append("</g>")
    return width, height + len(lines) * _NOTE_LINE + _MARGIN


def _swatches(layout: _StateLayout) -> list[Swatch]:
    """The kinds of states, dots and transitions that are drawn."""
    swatches = [
        replace(swatch, shape=swatch.shape.replace("/>", ' rx="4"/>'))
        for swatch in box_swatches(layout.diagram.steps, "State")
    ]
    if layout.initial:
        swatches.append(shape_swatch("m-start", _dots(12, 7, -1), "Start"))
    if layout.terminals:
        # A ring of the full size does not fit.
        ring = f'<g transform="translate(3 0) scale(0.75)">{_dots(12, 9.3, 1)}</g>'
        swatches.append(shape_swatch("m-end", ring, "End"))
    kinds = {item.focal for item in layout.machine.transitions}
    return swatches + [line_swatch(*style) for kind, style in _STYLES.items() if kind in kinds]
