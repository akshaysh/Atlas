"""Draw the swimlane of a blueprint: who does which step, and where work changes hands.

``build_swimlane_diagram`` takes the diagram from the blueprint, and
``render_swimlane_panel`` draws it as an HTML fragment. As in ``flow_view``, every text is
untrusted and is escaped where it is written.

Both orientations have one layout, in which ``u`` runs along the lanes and ``v`` across them;
only ``_Layout.point`` knows which of them is x. Steps stand on a grid of ranks and lanes, one
in each cell. Arrows turn in the gutters between the ranks and run along the lanes in channels
beside the steps, so that none passes through a step.
"""

from __future__ import annotations

import html
import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import pairwise

from atlas.blueprint.spec import (
    SequenceActor,
    SwimlaneDiagram,
    SwimlaneEdge,
    SwimlaneStep,
    swimlane_from_blueprint,
)
from atlas.common.text import clean_text, escape_text, wrap_text
from atlas.output.svg import (
    Point,
    Swatch,
    diagram_panel,
    draw_arrow,
    draw_pill,
    fit_mono,
    fit_text,
    line_swatch,
    node_ends,
    num,
    open_node,
    pill_width,
    shape_swatch,
)


def build_swimlane_diagram(arch_spec: dict | None) -> SwimlaneDiagram | None:
    """The swimlane of a blueprint, or None if it has none.

    Raises ``ValueError`` if the blueprint has one that is not valid.
    """
    if arch_spec is None or "swimlane" not in arch_spec:
        return None
    return swimlane_from_blueprint(arch_spec["swimlane"])


# -- Boxes, also those of the sequence -------------------------------------

_PADDING = 12  # between the outline of a box and its texts
_TITLE_LINE, _SUB_LINE = 18, 16
_MIN_BOX = 56
# The mono font without its letter spacing, as a part of the width with it.
EYEBROW_ROOM = 0.85
EYEBROW_CSS = """
.canvas-card .d-eyebrow { font: 600 11px var(--font-mono); letter-spacing: 0.08em;
  fill: var(--muted); }
.canvas-card .f-note { margin: 0; padding: 0 24px 12px; color: var(--muted); }
"""


def _box_lines(box: SwimlaneStep | SequenceActor, width: float) -> list[tuple[str, int, str]]:
    """Class, height and markup of each line of text: at most two each of label and subtitle."""
    found = []
    for text, style, size, height in (
        (box.label, "d-title", 15, _TITLE_LINE),
        (box.subtitle, "d-sub", 12, _SUB_LINE),
    ):
        room = width - 2 * _PADDING
        lines = wrap_text(text, room, size)
        if len(lines) > 2:
            lines = [html.escape(lines[0]), fit_text(" ".join(lines[1:]), room, size)]
        else:
            lines = [html.escape(line) for line in lines]
        found += [(style, height, line) for line in lines]
    return found


def box_height(boxes: Sequence[SwimlaneStep | SequenceActor], width: float) -> int:
    """The height that all ``boxes`` have, so that each has room for its texts."""
    needed = max(sum(height for _, height, _ in _box_lines(box, width)) for box in boxes)
    return max(_MIN_BOX, needed + 2 * _PADDING)


def draw_box(
    box: SwimlaneStep | SequenceActor,
    center: Point,
    width: float,
    height: float,
    number: int | None,
) -> str:
    """A step or an actor; ``number`` is that in ``svg.node_ends``, for the report."""
    x, y = center
    name = ": ".join(text for text in (box.label, box.subtitle) if text)
    parts = [
        open_node("d-focal" if box.focal else "d-plain", name, box.area, number),
        f'<rect class="d-box" x="{num(x - width / 2)}" y="{num(y - height / 2)}" '
        f'width="{num(width)}" height="{num(height)}"/>',
    ]
    lines = _box_lines(box, width)
    y -= sum(line_height for _, line_height, _ in lines) / 2
    for style, line_height, line in lines:
        y += line_height
        parts.append(
            f'<text class="{style}" x="{num(x)}" y="{num(y - 4)}" '
            f'text-anchor="middle">{line}</text>'
        )
    return "".join([*parts, "</g>"])


def box_swatches(boxes: Sequence[SwimlaneStep | SequenceActor], name: str) -> list[Swatch]:
    shape = '<rect class="d-box" x="1" y="1" width="22" height="12"/>'
    kinds = ((False, "d-plain", name), (True, "d-focal", f"Focal {name.lower()}"))
    return [
        shape_swatch(style, shape, text)
        for focal, style, text in kinds
        if any(box.focal == focal for box in boxes)
    ]


def with_note(panel: str, note: str) -> str:
    """``panel`` with the note of its diagram above the legend."""
    if not note:
        return panel
    legend = '<div class="legend-bar">'
    return panel.replace(legend, f'<p class="f-note">{escape_text(note)}</p>\n{legend}', 1)


# -- Layout ----------------------------------------------------------------

_MARGIN = 32
_STEP_WIDTH = 184
_HEADER_HEIGHT = 44  # of the lane headers above vertical lanes
_HEADER_WIDTHS = (112, 224)  # of those beside horizontal lanes: the least and the most
_HEADER_PADDING = 16
_LANE_PADDING = 26  # between a divider and the steps or channels; a watermark fits into it
_TRACK = 14  # between lines beside each other
_SIDE = 16  # between a step and the nearest track, with room for an arrowhead
_MIN_GUTTER = 48
_END_ROOM = 24  # before the first and after the last rank if no line turns there
_PILL_TEXT = 110
# Where lines may meet the side of a step, as parts of half of it. The middle comes first.
_SLOTS = (0.4, 0.8, 0.2, 0.6)

_WATERMARK_FROM = 500  # the length of a lane above which its label is repeated
_WATERMARK_EVERY = {"vertical": 400, "horizontal": 600}
_WATERMARK_REST = 200  # what has to be left of the lane after a repeat


@dataclass(eq=False)
class _Turn:
    """A part of a route that runs across the lanes in a gutter, or only its label there."""

    gutter: int
    start: float = 0  # v
    end: float = 0
    u: float = 0


@dataclass(eq=False)
class _Route:
    edge: SwimlaneEdge
    label: str
    leaves: float = 0  # offsets from the middle of the side of a step
    arrives: float = 0
    turns: list[_Turn] = field(default_factory=list)
    channel: tuple[int, int] | None = None  # lane, and -1 or 1 for the side of its steps
    track: float = 0  # v of the part in the channel
    points: list[Point] = field(default_factory=list)  # u and v
    label_at: Point = (0, 0)

    @property
    def labelled(self) -> _Turn:
        """The turn that has the label: the longest one, with the most room."""
        return max(self.turns, key=lambda turn: abs(turn.end - turn.start))


def _pack(spans: Sequence[tuple[float, float]], gap: float) -> list[int]:
    """A track for each span, so that those in one track are more than ``gap`` apart."""
    tracks: list[list[tuple[float, float]]] = []
    chosen = []
    for low, high in spans:
        free = (
            number
            for number, track in enumerate(tracks)
            if all(high + gap < start or end + gap < low for start, end in track)
        )
        number = next(free, len(tracks))
        if number == len(tracks):
            tracks.append([])
        tracks[number].append((low, high))
        chosen.append(number)
    return chosen


def _forward(diagram: SwimlaneDiagram) -> list[tuple[str, str]]:
    """The edges without those that close a cycle, as pairs of source and target."""
    following: dict[str, list[str]] = {step.id: [] for step in diagram.steps}
    entered = set()
    for edge in diagram.edges:
        following[edge.source].append(edge.target)
        entered.add(edge.target)
    kept: list[tuple[str, str]] = []
    done: dict[str, bool] = {}  # False while the steps after it are visited

    def visit(name: str) -> None:
        done[name] = False
        for target in following[name]:
            if target not in done:
                visit(target)
            if done[target]:
                kept.append((name, target))
        done[name] = True

    for step in sorted(diagram.steps, key=lambda step: step.id in entered):
        if step.id not in done:
            visit(step.id)
    return kept


def _ranks(diagram: SwimlaneDiagram) -> dict[str, int]:
    """How far along its lane each step is: after all that lead to it, and alone in its cell."""
    before: dict[str, set[str]] = defaultdict(set)
    for source, target in _forward(diagram):
        before[target].add(source)
    ranks: dict[str, int] = {}
    taken: set[tuple[str, int]] = set()
    waiting = list(diagram.steps)
    while waiting:
        step = next(step for step in waiting if before[step.id] <= ranks.keys())
        waiting.remove(step)
        rank = max((ranks[name] + 1 for name in before[step.id]), default=0)
        while (step.lane, rank) in taken:
            rank += 1
        ranks[step.id] = rank
        taken.add((step.lane, rank))
    return ranks


class _Layout:
    def __init__(self, diagram: SwimlaneDiagram) -> None:
        self.diagram = diagram
        self.is_vertical = diagram.orientation == "vertical"
        self.box = (_STEP_WIDTH, box_height(diagram.steps, _STEP_WIDTH))
        self.along, self.across = self.box[::-1] if self.is_vertical else self.box
        self.ranks = _ranks(diagram)
        numbers = {lane.id: number for number, lane in enumerate(diagram.lanes)}
        self.lanes = {step.id: numbers[step.lane] for step in diagram.steps}
        if self.is_vertical:
            self.header: float = _HEADER_HEIGHT
        else:
            least, most = _HEADER_WIDTHS
            # Without the padding of a pill, but with that of a header. Its width is rounded down.
            text = max(pill_width(clean_text(lane.label).upper()) - 13 for lane in diagram.lanes)
            needed = text / EYEBROW_ROOM + 2 * _HEADER_PADDING
            self.header = min(most, max(least, needed))
        self.routes = self._routes()
        self._place_lanes()
        self._place_ranks()
        for route in self.routes:
            self._finish(route)
        for route in self.routes:
            route.label_at = self._label_place(route)

    def point(self, u: float, v: float) -> Point:
        return (v, u) if self.is_vertical else (u, v)

    def center(self, name: str) -> tuple[float, float]:
        """``u`` and ``v`` of the center of a step."""
        return self.rank_at[self.ranks[name]], self.lane_at[self.lanes[name]]

    def _routes(self) -> list[_Route]:
        """Decide where each line leaves, turns and arrives."""
        members: dict[int, list[str]] = defaultdict(list)
        for name in sorted(self.ranks, key=lambda name: self.ranks[name]):
            members[self.lanes[name]].append(name)
        places = {name: n for names in members.values() for n, name in enumerate(names)}
        # Offsets in use between two steps that follow each other in a lane. Both share them,
        # so that no line that leaves one lies on a line that arrives at the other.
        used: dict[tuple[int, int], set[float]] = defaultdict(set)
        routes = [_Route(edge, fit_mono(edge.label, _PILL_TEXT)) for edge in self.diagram.edges]

        def ends(route: _Route) -> tuple[str, str]:
            return route.edge.source, route.edge.target

        for route in routes:
            source, target = ends(route)
            gap = (self.lanes[target], places[target])
            if (
                self.lanes[source] == self.lanes[target]
                and places[source] + 1 == places[target]
                and not used[gap]
            ):
                used[gap].add(0)
                route.turns = [_Turn(self.ranks[source] + 1)]

        def slot(gap: tuple[int, int], sign: int) -> float:
            options = [0.0, *(way * slot for slot in _SLOTS for way in (sign, -sign))]
            chosen = next((option for option in options if option not in used[gap]), sign * 0.4)
            used[gap].add(chosen)
            return chosen * self.across / 2

        for route in routes:
            if route.turns:
                continue
            source, target = ends(route)
            start, end = self.lanes[source], self.lanes[target]
            leaves, arrives = self.ranks[source] + 1, self.ranks[target]
            route.turns = [_Turn(leaves)]
            is_free = all(not leaves <= self.ranks[name] < arrives for name in members[end])
            side = -1 if start < end else 1
            if arrives < leaves or not is_free:
                route.turns.append(_Turn(arrives))
                route.channel = (end, side)
            route.leaves = slot((start, places[source] + 1), -1 if start > end else 1)
            route.arrives = slot((end, places[target]), side)
        return routes

    def _place_lanes(self) -> None:
        """``v`` of the lanes, their steps and the lines in their channels."""
        channels: dict[tuple[int, int], list[_Route]] = defaultdict(list)
        for route in self.routes:
            if route.channel:
                channels[route.channel].append(route)
        self.borders: list[float] = [_MARGIN]
        self.lane_at: list[float] = []
        for lane in range(len(self.diagram.lanes)):
            tracks = {}
            for side in (-1, 1):
                spans = [
                    (min(gutters), max(gutters))
                    for route in channels[lane, side]
                    for gutters in [[turn.gutter for turn in route.turns]]
                ]
                tracks[side] = _pack(spans, 0)
            above, below = (max(tracks[side], default=-1) + 1 for side in (-1, 1))
            middle = self.borders[-1] + _LANE_PADDING + above * _TRACK + self.across / 2
            self.lane_at.append(middle)
            for side in (-1, 1):
                for route, track in zip(channels[lane, side], tracks[side], strict=True):
                    route.track = middle + side * (self.across / 2 + (track + 1) * _TRACK)
            self.borders.append(middle + self.across / 2 + below * _TRACK + _LANE_PADDING)

    def _place_ranks(self) -> None:
        """``u`` of the steps and of the lines that turn between them."""
        gutters: dict[int, list[tuple[_Route, _Turn]]] = defaultdict(list)
        for route in self.routes:
            source, target = (
                self.lane_at[self.lanes[name]] for name in (route.edge.source, route.edge.target)
            )
            stops = [source + route.leaves, target + route.arrives]
            if route.channel:
                stops.insert(1, route.track)
            for turn, start, end in zip(route.turns, stops, stops[1:], strict=False):
                turn.start, turn.end = start, end
                gutters[turn.gutter].append((route, turn))

        count = max(self.ranks.values()) + 1
        self.start: float = _MARGIN  # of the lanes, with their headers
        self.rank_at: list[float] = []
        u = self.start + self.header
        for gutter in range(count + 1):
            members = gutters[gutter]
            spans, widths = [], []
            for route, turn in members:
                low, high = sorted((turn.start, turn.end))
                width: float = _TRACK
                if route.label and turn is route.labelled:
                    pill = (pill_width(route.label), 16)
                    along, across = pill[::-1] if self.is_vertical else pill
                    middle = (low + high) / 2
                    low, high = min(low, middle - across / 2), max(high, middle + across / 2)
                    width = along + 10
                spans.append((low, high))
                widths.append(width)
            chosen = _pack(spans, 6)
            tracks = [
                max(width for width, track in zip(widths, chosen, strict=True) if track == number)
                for number in range(max(chosen, default=-1) + 1)
            ]
            room = sum(tracks) + 2 * _SIDE if tracks else 0
            size = max(room, _MIN_GUTTER if 0 < gutter < count else _END_ROOM)
            first = u + (size - sum(tracks)) / 2
            for (_, turn), track in zip(members, chosen, strict=True):
                turn.u = first + sum(tracks[:track]) + tracks[track] / 2
            u += size
            if gutter < count:
                self.rank_at.append(u + self.along / 2)
                u += self.along
        self.end = u

    def _finish(self, route: _Route) -> None:
        """The corners of a line."""
        (from_u, _), (to_u, _) = (
            self.center(name) for name in (route.edge.source, route.edge.target)
        )
        route.points = [
            (from_u + self.along / 2, route.turns[0].start),
            *(point for t in route.turns for point in ((t.u, t.start), (t.u, t.end))),
            (to_u - self.along / 2, route.turns[-1].end),
        ]

    def _label_place(self, route: _Route) -> Point:
        """The center of a label, where no other line passes behind it if there is room."""
        turn = route.labelled
        low, high = sorted((turn.start, turn.end))
        middle = (low + high) / 2
        half = (pill_width(route.label) if self.is_vertical else 16) / 2
        crossing = [
            v
            for other in self.routes
            if other is not route
            for (u, v), (to_u, to_v) in pairwise(other.points)
            if v == to_v and min(u, to_u) < turn.u < max(u, to_u)
        ]
        steps = range(int(max(0, high - low - 2 * half)) + 1)
        options = [middle, *(low + half + step for step in steps)] if len(steps) > 1 else [middle]

        def rank(option: float) -> tuple[float, float]:
            clear = min((abs(option - v) for v in crossing), default=math.inf)
            return -min(clear, half + 6), abs(option - middle)

        return turn.u, min(options, key=rank)


# -- Panel -----------------------------------------------------------------

_EDGE_STYLES = {
    "normal": ("s-normal", "Next step"),
    "handoff": ("d-strong", "Handoff"),
    "focal": ("d-strong s-focal", "Focal handoff"),
    "danger": ("d-danger", "Failure or stop"),
}
# "grid" in the class of a divider tells ``layout_check`` that it is no arrow. The accent is
# that of focal boxes, as --accent is the color of all lines in some profiles.
_CSS = (
    EYEBROW_CSS
    + """
.canvas-card .s-grid { fill: none; stroke: var(--rule-solid); stroke-width: 1; }
.canvas-card .s-watermark { opacity: 0.4; }
.canvas-card .s-focal .d-line { stroke: var(--focus-edge); }
.canvas-card .s-focal .d-head { fill: var(--focus-edge); }
"""
)


def render_swimlane_panel(diagram: SwimlaneDiagram, *, in_report: bool = False) -> str:
    """``diagram`` as an HTML fragment with its own style sheet.

    It needs the CSS variables of a profile, see ``design.render_tokens_css``. A step with an
    area has its name in ``data-area``, as the cards of the map do. ``in_report`` adds what the
    script of the report needs.
    """
    layout = _Layout(diagram)
    numbers = {step.id: number for number, step in enumerate(diagram.steps)} if in_report else {}
    labels = {step.id: step.label for step in diagram.steps}
    parts = [_dividers(layout), *_lane_labels(layout)]
    pills = []
    for route in layout.routes:
        edge = route.edge
        name = f"From {labels[edge.source]} to {labels[edge.target]}"
        if edge.label:
            name += f": {edge.label}"
        ends = node_ends(numbers[edge.source], numbers[edge.target]) if numbers else ""
        arrow = draw_arrow([layout.point(*point) for point in route.points])
        parts.append(
            f'<g class="{_EDGE_STYLES[edge.kind][0]}"{ends}>'
            f"<title>{escape_text(name)}</title>{arrow}</g>"
        )
        if pill := draw_pill(route.label, *layout.point(*route.label_at)):
            pills.append(f"<g{ends}>{pill}</g>" if ends else pill)
    # Above all lines, as a line may have to pass behind the label of another.
    parts += pills
    parts += [
        draw_box(step, layout.point(*layout.center(step.id)), *layout.box, numbers.get(step.id))
        for step in diagram.steps
    ]
    width, height = layout.point(layout.end + _MARGIN, layout.borders[-1] + _MARGIN)
    kinds = {edge.kind for edge in diagram.edges}
    swatches = box_swatches(diagram.steps, "Step") + [
        line_swatch(*style) for kind, style in _EDGE_STYLES.items() if kind in kinds
    ]
    legend = "Legend · Lane carries owner"
    panel = diagram_panel(_CSS, "Swimlane", width, height, parts, legend, swatches)
    return with_note(panel, diagram.note)


def _dividers(layout: _Layout) -> str:
    """The hairlines around the lanes, and the one between them and their headers."""
    lines = [((layout.start, v), (layout.end, v)) for v in layout.borders]
    header = layout.start + layout.header
    lines.append(((header, layout.borders[0]), (header, layout.borders[-1])))
    path = "".join(
        f"M{num(x)} {num(y)}L{num(to_x)} {num(to_y)}"
        for start, end in lines
        for (x, y), (to_x, to_y) in [(layout.point(*start), layout.point(*end))]
    )
    return f'<path class="s-grid" d="{path}"/>'


def _lane_labels(layout: _Layout) -> list[str]:
    """The header of each lane, and its repeats along a lane that is long."""
    diagram = layout.diagram
    every = _WATERMARK_EVERY[diagram.orientation]
    length = layout.end - layout.start
    parts = []
    for number, lane in enumerate(diagram.lanes):
        top, bottom = layout.borders[number : number + 2]
        room = (bottom - top if layout.is_vertical else layout.header) - 2 * _HEADER_PADDING
        shown = fit_mono(clean_text(lane.label).upper(), room * EYEBROW_ROOM)
        text = html.escape(shown)
        if layout.is_vertical:
            x, y, anchor = (top + bottom) / 2, layout.start + layout.header / 2 + 4, "middle"
        else:
            x, y, anchor = layout.start + _HEADER_PADDING, layout.lane_at[number] + 4, "start"
        parts.append(
            f'<g class="s-lane"><title>{escape_text(lane.label)}</title><text class="d-mono '
            f'd-eyebrow" x="{num(x)}" y="{num(y)}" text-anchor="{anchor}">{text}</text></g>'
        )
        if length <= _WATERMARK_FROM:
            continue
        # A watermark is at the same place across the lane as a vertical header, but above the
        # steps of a horizontal lane.
        size = 12 if layout.is_vertical else (pill_width(shown) - 14) / EYEBROW_ROOM
        steps = [
            layout.center(step.id)[0] for step in diagram.steps if layout.lanes[step.id] == number
        ]
        pill_boxes = [
            (px - pw / 2 - 6, px + pw / 2 + 6, py)
            for route in layout.routes
            if route.label
            for px, py in [layout.point(*route.label_at)]
            for pw in [pill_width(route.label)]
        ]
        for offset in range(every, int(length - _WATERMARK_REST) + 1, every):
            u = layout.start + offset
            if layout.is_vertical:
                if any(abs(u - 4 - step) < (layout.along + size) / 2 + 4 for step in steps):
                    continue
                y = u
            else:
                y = top + 16
                wm_left, wm_right = u, u + size
                if any(
                    abs(py - y) < 16 and left < wm_right and right > wm_left
                    for left, right, py in pill_boxes
                ):
                    continue
                x = u
            parts.append(
                f'<g class="s-watermark" aria-hidden="true"><text class="d-mono d-eyebrow" '
                f'x="{num(x)}" y="{num(y)}" text-anchor="{anchor}">{text}</text></g>'
            )
    return parts
