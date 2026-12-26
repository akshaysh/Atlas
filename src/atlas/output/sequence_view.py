"""Draw the sequence of a blueprint: who sends what to whom, from top to bottom.

``build_sequence_diagram`` takes the diagram from the blueprint, and
``render_sequence_panel`` draws it as an HTML fragment. As in ``flow_view``, every text is
untrusted and is escaped where it is written.

Each message has a row of its own. A fragment, with its messages, stands before the message
that follows it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from atlas.blueprint.spec import (
    SequenceDiagram,
    SequenceFragment,
    SequenceMessage,
    sequence_from_blueprint,
)
from atlas.common.text import escape_text
from atlas.output.svg import (
    Point,
    Swatch,
    diagram_panel,
    draw_arrow,
    draw_pill,
    fit_mono,
    node_ends,
    num,
    pill_width,
    shape_swatch,
)
from atlas.output.swimlane_view import (
    EYEBROW_CSS,
    box_height,
    box_swatches,
    draw_box,
    with_note,
)


def build_sequence_diagram(arch_spec: dict | None) -> SequenceDiagram | None:
    """The sequence of a blueprint, or None if it has none.

    Raises ``ValueError`` if the blueprint has one that is not valid.
    """
    if arch_spec is None or "sequence" not in arch_spec:
        return None
    return sequence_from_blueprint(arch_spec["sequence"])


# -- Layout ----------------------------------------------------------------

_MARGIN = 32
_ACTOR_WIDTH = 168
_MIN_GAP = 208  # between two lifelines
_ROW = 38  # from what is above a message to its arrow, with its label in between
_LABEL_RISE = 12  # of the center of a label above its arrow
_LABEL_TEXT, _SELF_TEXT = 240, 180
_LABEL_SIDE = 20  # on both sides of a label, where its arrow shows
_BAR = 8
_NESTED = 4  # how far a bar on another one is to the right of it
_MAX_NESTED = 3
_MIN_BAR = 16
_LOOP, _LOOP_HEIGHT = 32, 22  # of a message to its own sender
_FRAME_SIDE = 48  # from the edge of a frame to the outer lifelines in it
_FRAME_GAP, _FRAME_HEADER, _FRAME_BOTTOM = 20, 24, 22
_MIN_FRAME = 240  # wide, for the guard
_TAB_WIDTH, _TAB_HEIGHT = 48, 20


@dataclass(eq=False)
class _Row:
    message: SequenceMessage
    source: int  # number of the actor
    target: int
    label: str
    y: float

    @property
    def is_self(self) -> bool:
        return self.source == self.target

    @property
    def end(self) -> float:
        """Where the message arrives."""
        return self.y + _LOOP_HEIGHT if self.is_self else self.y


@dataclass(eq=False)
class _Bar:
    actor: int
    depth: int
    start: float
    end: float


@dataclass(eq=False)
class _Frame:
    fragment: SequenceFragment
    top: float
    bottom: float
    regions: list[list[_Row]]
    dividers: list[float]


class _Layout:
    def __init__(self, diagram: SequenceDiagram) -> None:
        self.diagram = diagram
        self.numbers = {actor.id: number for number, actor in enumerate(diagram.actors)}
        self.box_height = box_height(diagram.actors, _ACTOR_WIDTH)
        self.rows: list[_Row] = []
        self.frames: list[_Frame] = []
        self.bars: list[_Bar] = []
        self.y: float = _MARGIN + self.box_height
        self._place_rows()
        self.bottom = self.y + 32  # of the lifelines
        self.xs = self._columns()
        self.width = _MARGIN + max(
            self.xs[-1] + _ACTOR_WIDTH / 2,
            *(self.self_label_end(row) for row in self.rows if row.is_self),
            *(self.frame_sides(frame)[1] for frame in self.frames),
            0,
        )

    # -- Down --------------------------------------------------------------

    def _place_rows(self) -> None:
        open_bars: list[_Bar] = []
        main: list[_Row] = []
        fragments = sorted(self.diagram.fragments, key=lambda fragment: fragment.after_message)
        for number in range(len(self.diagram.messages) + 1):
            while fragments and fragments[0].after_message == number:
                frame, open_bars = self._add_frame(fragments.pop(0), open_bars)
                main += [row for region in frame.regions for row in region]
            if number < len(self.diagram.messages):
                main.append(self._add_row(self.diagram.messages[number], open_bars))
        self._close(open_bars, main)

    def _add_row(self, message: SequenceMessage, open_bars: list[_Bar]) -> _Row:
        """Place a message. It may start a bar of its target or end the last of its source."""
        source, target = self.numbers[message.source], self.numbers[message.target]
        self.y += _ROW
        room = _SELF_TEXT if source == target else _LABEL_TEXT
        row = _Row(message, source, target, fit_mono(message.label, room), self.y)
        self.y = row.end
        self.rows.append(row)
        if message.kind == "return":
            ended = next((bar for bar in reversed(open_bars) if bar.actor == source), None)
            if ended is not None:
                ended.end = row.y
                open_bars.remove(ended)
        if message.activate:
            depth = sum(bar.actor == target for bar in open_bars)
            bar = _Bar(target, min(depth, _MAX_NESTED), row.end, row.end + _MIN_BAR)
            open_bars.append(bar)
            self.bars.append(bar)
        return row

    def _add_frame(
        self, fragment: SequenceFragment, before: list[_Bar]
    ) -> tuple[_Frame, list[_Bar]]:
        """Place a fragment, and say which of the bars ``before`` it may go on after it."""
        self.y += _FRAME_GAP
        frame = _Frame(fragment, self.y, 0, [], [])
        going_on: set[_Bar] = set()
        for number, region in enumerate(fragment.regions):
            if number:
                frame.dividers.append(self.y)
            self.y += _FRAME_HEADER
            # Only one of the regions happens, so each starts with the same bars.
            open_bars = list(before)
            rows = [self._add_row(message, open_bars) for message in region.messages]
            going_on.update(open_bars)
            self._close([bar for bar in open_bars if bar not in before], rows)
            frame.regions.append(rows)
            self.y += _FRAME_BOTTOM
        if len(fragment.regions) == 1:  # which may also not happen at all
            going_on.update(before)
        frame.bottom = self.y
        self.frames.append(frame)
        return frame, [bar for bar in before if bar in going_on]

    def _close(self, bars: list[_Bar], rows: list[_Row]) -> None:
        """End bars without a return where their actor last takes part in ``rows``."""
        for bar in bars:
            ends = [row.end for row in rows if bar.actor in (row.source, row.target)]
            bar.end = max([bar.end, *ends])

    # -- Across ------------------------------------------------------------

    def _columns(self) -> list[float]:
        """The lifelines, far enough apart for the labels between them."""
        gaps = [float(_MIN_GAP)] * (len(self.numbers) - 1)
        for row in sorted(self.rows, key=lambda row: abs(row.source - row.target)):
            low, high = sorted((row.source, row.target))
            needed = pill_width(row.label) + 2 * _LABEL_SIDE
            if row.is_self:
                high += 1
                needed += _LOOP + _BAR + _NESTED * _MAX_NESTED
                if high > len(gaps):  # nothing is beside it
                    continue
            missing = needed - sum(gaps[low:high])
            if missing > 0:
                for number in range(low, high):
                    gaps[number] += missing / (high - low)
        xs = [_MARGIN + _ACTOR_WIDTH / 2]
        for gap in gaps:
            xs.append(xs[-1] + gap)
        return xs

    def side(self, actor: int, y: float, right: bool) -> float:
        """Where a message meets the lifeline of ``actor``, or the bars that are on it."""
        depths = [
            bar.depth for bar in self.bars if bar.actor == actor and bar.start <= y <= bar.end
        ]
        if not depths:
            return self.xs[actor]
        return self.xs[actor] + (_BAR / 2 + max(depths) * _NESTED if right else -_BAR / 2)

    def points(self, row: _Row) -> list[Point]:
        if row.is_self:
            start, end = (self.side(row.source, y, True) for y in (row.y, row.end))
            turn = max(start, end) + _LOOP
            return [(start, row.y), (turn, row.y), (turn, row.end), (end, row.end)]
        right = row.source < row.target
        return [
            (self.side(row.source, row.y, right), row.y),
            (self.side(row.target, row.y, not right), row.y),
        ]

    def label_at(self, row: _Row) -> Point:
        """The center of a label: above the arrow, or beside one that turns back."""
        points = self.points(row)
        if row.is_self:
            return points[1][0] + 8 + pill_width(row.label) / 2, (row.y + row.end) / 2
        return (self.xs[row.source] + self.xs[row.target]) / 2, row.y - _LABEL_RISE

    def self_label_end(self, row: _Row) -> float:
        return self.label_at(row)[0] + pill_width(row.label) / 2

    def frame_sides(self, frame: _Frame) -> tuple[float, float]:
        """The left and the right side of a frame, around all that is in it."""
        rows = [row for region in frame.regions for row in region]
        xs = [self.xs[actor] for row in rows for actor in (row.source, row.target)]
        left = min(xs) - _FRAME_SIDE
        labels = [self.self_label_end(row) + 12 for row in rows if row.is_self]
        return left, max(max(xs) + _FRAME_SIDE, left + _MIN_FRAME, *labels, 0)


# -- Panel -----------------------------------------------------------------

_MESSAGE_STYLES = {
    "sync": ("q-sync", "Call"),
    "return": ("d-dashed", "Return"),
    "async": ("d-dashed", "Asynchronous"),
    "headline": ("q-headline", "Headline"),
}
# The words "grid", "frame" and "badge" in a class tell ``layout_check`` that a lifeline is no
# arrow, and that neither a fragment nor a bar is a box that others may not overlap. The
# accent is that of focal boxes, as --accent is the color of all lines in some profiles.
_CSS = (
    EYEBROW_CSS
    + """
.canvas-card .q-life-grid { fill: none; stroke: var(--structure); stroke-width: 1;
  stroke-dasharray: 3 3; }
.canvas-card .q-bar-badge { fill: var(--surface); stroke: var(--structure); stroke-width: 1; }
.canvas-card .q-frame { fill: none; stroke: var(--structure); stroke-width: 1; }
.canvas-card .q-frame-tab { fill: var(--paper-alt); stroke: var(--structure); stroke-width: 1; }
.canvas-card .q-frame-divider { fill: none; stroke: var(--structure); stroke-width: 1;
  stroke-dasharray: 5 4; }
.canvas-card .q-text .d-pill { stroke: none; }
.canvas-card .q-text .d-mono { fill: var(--ink); }
.canvas-card .q-guard .d-mono { fill: var(--muted); }
.canvas-card .d-open-head { fill: none; stroke: var(--structure); stroke-width: 1.5; }
.canvas-card .q-headline .d-line { stroke: var(--focus-edge); }
.canvas-card .q-headline .d-head { fill: var(--focus-edge); }
"""
)


def render_sequence_panel(diagram: SequenceDiagram, *, in_report: bool = False) -> str:
    """``diagram`` as an HTML fragment with its own style sheet.

    It needs the CSS variables of a profile, see ``design.render_tokens_css``. An actor with an
    area has its name in ``data-area``, as the cards of the map do. ``in_report`` adds what the
    script of the report needs.
    """
    layout = _Layout(diagram)
    top = _MARGIN + layout.box_height
    parts = [
        f'<path class="q-life-grid" d="M{num(x)} {num(top)}L{num(x)} {num(layout.bottom)}"/>'
        for x in layout.xs
    ]
    parts += [_frame_svg(layout, frame) for frame in layout.frames]
    # A bar on another one comes later, and so on top of it.
    parts += [
        _bar_svg(layout.xs[bar.actor] + bar.depth * _NESTED, bar.start, bar.end - bar.start)
        for bar in layout.bars
    ]
    parts += [_message_svg(layout, row, in_report) for row in layout.rows]
    parts += [
        draw_box(
            actor,
            (x, _MARGIN + layout.box_height / 2),
            _ACTOR_WIDTH,
            layout.box_height,
            number if in_report else None,
        )
        for number, (actor, x) in enumerate(zip(diagram.actors, layout.xs, strict=True))
    ]
    legend = "Legend · Line carries kind"
    height = layout.bottom + _MARGIN
    swatches = _swatches(layout)
    panel = diagram_panel(_CSS, "Sequence", layout.width, height, parts, legend, swatches)
    return with_note(panel, diagram.note)


def _bar_svg(x: float, y: float, height: float) -> str:
    return (
        f'<rect class="q-bar-badge" x="{num(x - _BAR / 2)}" y="{num(y)}" width="{_BAR}" '
        f'height="{num(height)}"/>'
    )


def _arrow(points: Sequence[Point], kind: str) -> str:
    return draw_arrow(points, is_open=kind == "async")


def _message_svg(layout: _Layout, row: _Row, in_report: bool) -> str:
    message, actors = row.message, layout.diagram.actors
    name = f"From {actors[row.source].label} to {actors[row.target].label}: {message.label}"
    ends = node_ends(row.source, row.target) if in_report else ""
    return (
        f'<g class="q-text {_MESSAGE_STYLES[message.kind][0]}"{ends}>'
        f"<title>{escape_text(name)}</title>{_arrow(layout.points(row), message.kind)}"
        f"{draw_pill(row.label, *layout.label_at(row))}</g>"
    )


def _frame_svg(layout: _Layout, frame: _Frame) -> str:
    """The frame of a fragment, its operator in a tab, and the guard of each region."""
    left, right = layout.frame_sides(frame)
    top, operator = frame.top, frame.fragment.operator
    guards = [region.guard for region in frame.fragment.regions]
    parts = [
        f'<g class="q-text q-guard"><title>{escape_text(f"{operator}: {' / '.join(guards)}")}'
        f'</title><rect class="q-frame" x="{num(left)}" y="{num(top)}" '
        f'width="{num(right - left)}" height="{num(frame.bottom - top)}"/>',
        *(
            f'<path class="q-frame-divider" d="M{num(left)} {num(y)}L{num(right)} {num(y)}"/>'
            for y in frame.dividers
        ),
        f'<rect class="q-frame-tab" x="{num(left)}" y="{num(top)}" width="{_TAB_WIDTH}" '
        f'height="{_TAB_HEIGHT}"/><text class="d-mono d-eyebrow" '
        f'x="{num(left + _TAB_WIDTH / 2)}" y="{num(top + 14)}" text-anchor="middle">'
        f"{operator.upper()}</text>",
    ]
    start = left + _TAB_WIDTH + 4
    brackets = pill_width("[]")
    for guard, y in zip(guards, [top, *frame.dividers], strict=True):
        text = f"[{fit_mono(guard, right - start - brackets - 8)}]"
        parts.append(draw_pill(text, start + pill_width(text) / 2, y + _TAB_HEIGHT / 2 + 1))
    return "".join([*parts, "</g>"])


def _swatches(layout: _Layout) -> list[Swatch]:
    """The kinds of actors, messages and marks that are drawn."""
    kinds = {row.message.kind for row in layout.rows}
    swatches = box_swatches(layout.diagram.actors, "Actor")
    swatches += [
        Swatch(style, 28, 12, _arrow([(0, 6), (28, 6)], kind), text)
        for kind, (style, text) in _MESSAGE_STYLES.items()
        if kind in kinds
    ]
    if layout.bars:
        swatches.append(shape_swatch("q-active", _bar_svg(12, 1, 12), "Active"))
    if layout.frames:
        frame = (
            '<rect class="q-frame" x="1" y="1" width="22" height="12"/>'
            '<rect class="q-frame-tab" x="1" y="1" width="9" height="5"/>'
        )
        swatches.append(shape_swatch("q-fragment", frame, "Fragment"))
    return swatches
