"""Draw the data model of a blueprint: its entities, and how many of one belong to another.

As in ``flow_view``, every text is untrusted and is escaped where it is written.

The layout is also that of ``db_schema_view``. Cards stand on a grid. Lines meet them at the
left and the right side only, turn in the gutters between the columns and pass other columns
in the channels between the rows, so that none passes through a card.
"""

from __future__ import annotations

import copy
import math
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import combinations, zip_longest

from atlas.blueprint.spec import (
    DataModelDiagram,
    DataModelEntity,
    DataModelField,
    data_model_from_blueprint,
)
from atlas.common.text import clean_text, escape_text, text_width
from atlas.output.svg import (
    Point,
    Swatch,
    diagram_panel,
    draw_pill,
    fit_mono,
    fit_text,
    node_ends,
    num,
    open_node,
    pill_width,
    shape_swatch,
)
from atlas.output.swimlane_view import EYEBROW_CSS, with_note


def build_data_model_diagram(arch_spec: dict | None) -> DataModelDiagram | None:
    """The data model of a blueprint, if it has one; ``ValueError`` if that is not valid."""
    if arch_spec is None or "data_model" not in arch_spec:
        return None
    return data_model_from_blueprint(arch_spec["data_model"])


# -- Layout of cards, also that of the database schema ---------------------

_MARGIN = 32
_TRACK = 12  # between lines beside each other
_SIDE = 24  # between a card and the nearest turn, with room for an arrowhead
_TAG_GAP = 8  # around what is written at the end of a line
_MIN_GUTTER, _MIN_CHANNEL = 64, 40
_MAX_SPREAD, _MIN_SPREAD = 28, 18  # between lines that meet a side of a card anywhere
_ROW_SPREAD = 16  # between the outer two of the lines at the same row
_FRAME_PAD, _FRAME_HEADER = 16, 20
_OVERLAP = 1000  # how much worse than a crossing it is if a line lies on another
# How much lower every other column is: not 0 only if lines would lie on each other.
_STAGGERS = (0, 12, 6)

_Cell = tuple[int, int]  # column and row
_Span = tuple[float, float]


@dataclass(eq=False)
class Card:
    """A box of the grid. All cards of a column get the width of its widest."""

    width: float
    height: float
    group: str = ""  # cards with the same one get a frame around them
    x: float = 0
    y: float = 0
    column: int = 0
    row: int = 0


@dataclass(eq=False)
class LinkEnd:
    card: int
    anchor: float | None = None  # below the top of the card, or None for anywhere
    tag: float = 0  # the width of what is written beside the card
    side: int = 1  # of the card: -1 for the left, 1 for the right
    order: tuple = ()  # among the lines at the same place
    y: float = 0
    tag_x: float = 0  # the center of the tag


@dataclass(eq=False)
class _Turn:
    """The upright part of a line in a gutter."""

    gutter: int
    ways: tuple[int, int]  # where it goes on at each end, as ``side``
    start: float = 0
    end: float = 0
    label_width: float = 0  # 0 if the line has its label elsewhere, or none
    track: int = 0
    x: float = 0

    @property
    def stubs(self) -> tuple[tuple[float, int], tuple[float, int]]:
        return (self.start, self.ways[0]), (self.end, self.ways[1])

    @property
    def span(self) -> _Span:
        return min(self.start, self.end), max(self.start, self.end)

    @property
    def reach(self) -> _Span:
        """The span with that of the label."""
        middle, half = (self.start + self.end) / 2, 8 if self.label_width else 0
        return min(self.span[0], middle - half), max(self.span[1], middle + half)


@dataclass(eq=False)
class Link:
    source: LinkEnd
    target: LinkEnd
    label: str = ""  # in the middle, already shortened
    channel: int | None = None  # number of the row below it
    turns: list[_Turn] = field(default_factory=list)
    points: list[Point] = field(default_factory=list)
    label_at: Point = (0, 0)

    @property
    def ends(self) -> tuple[LinkEnd, LinkEnd]:
        return self.source, self.target

    @property
    def labelled(self) -> _Turn:
        """The turn that has the label: the longest one."""
        return max(self.turns, key=lambda turn: abs(turn.end - turn.start))


def _pack(spans: Sequence[_Span]) -> list[int]:
    """A track for each span, so that those in one track do not overlap."""
    tracks: list[list[_Span]] = []
    chosen = []
    for low, high in spans:
        free = (
            number
            for number, track in enumerate(tracks)
            if all(high <= start or end <= low for start, end in track)
        )
        number = next(free, len(tracks))
        if number == len(tracks):
            tracks.append([])
        tracks[number].append((low, high))
        chosen.append(number)
    return chosen


def _place(cards: Sequence[Card], links: Sequence[Link]) -> None:
    """Choose the column and the row of each card: linked ones are close, and groups apart.

    Each group has a rectangle of cells to itself, in which the cards change places for as long
    as that makes the links shorter.
    """
    most = 3 if len(cards) <= 9 else 4
    groups: dict[str, list[int]] = defaultdict(list)
    for number, card in enumerate(cards):
        groups[card.group].append(number)
    at: dict[int, _Cell] = {}
    held: dict[_Cell, int | None] = {}
    areas: list[list[_Cell]] = []
    left = top = shelf = 0
    for members in groups.values():
        count = len(members)
        width = min(most, count if len(groups) == 1 else math.ceil(math.sqrt(count)))
        rows = math.ceil(count / width)
        if left + width > most:
            left, top, shelf = 0, top + shelf, 0
        cells = [(left + n % width, top + n // width) for n in range(rows * width)]
        at.update(zip(members, cells, strict=False))
        held.update(zip_longest(cells, members))
        areas.append(cells)
        left, shelf = left + width, max(shelf, rows)

    touching: dict[int | None, set[int]] = defaultdict(set)
    for number, link in enumerate(links):
        if link.source.card != link.target.card:
            for end in link.ends:
                touching[end.card].add(number)

    def cost(numbers: set[int]) -> float:
        total = 0.0
        for number in sorted(numbers):
            (column, row), (to_column, to_row) = (at[end.card] for end in links[number].ends)
            across = abs(column - to_column)
            total += {0: 1.6, 1: 1.0}.get(across, 1 + 2 * across) + 0.6 * abs(row - to_row)
            total += 0.1 * (column > to_column)
        return total

    def swap(cell: _Cell, other: _Cell) -> None:
        held[cell], held[other] = held[other], held[cell]
        for place in (cell, other):
            if (card := held[place]) is not None:
                at[card] = place

    for _ in range(20):
        improved = False
        for cells in areas:
            for cell, other in combinations(cells, 2):
                moved = touching[held[cell]] | touching[held[other]]
                before = cost(moved)
                swap(cell, other)
                if cost(moved) < before - 1e-6:
                    improved = True
                else:
                    swap(cell, other)
        if not improved:
            break
    # Without the columns and rows that are now empty.
    columns, rows_used = (sorted({cell[axis] for cell in at.values()}) for axis in (0, 1))
    for number, (column, row) in at.items():
        cards[number].column, cards[number].row = columns.index(column), rows_used.index(row)


def _cost(left: _Turn, right: _Turn) -> int:
    """How often two lines in a gutter meet if one turns to the left of the other."""
    total = 0
    for y, way in right.stubs:
        if way < 0:
            total += left.span[0] < y < left.span[1]
            total += _OVERLAP * any(way > 0 and abs(y - other) < 3 for other, way in left.stubs)
    for y, way in left.stubs:
        if way > 0:
            total += right.span[0] < y < right.span[1]
    return total


@dataclass(eq=False)
class CardLayout:
    """Cards and links with their places, for one choice of ``stagger``. See ``lay_out``."""

    cards: list[Card]
    links: list[Link]
    stagger: float
    tag_reach: tuple[float, float]
    overlaps: int = 0

    def __post_init__(self) -> None:
        self.columns = max(card.column for card in self.cards) + 1
        self.rows = max(card.row for card in self.cards) + 1
        self.groups: dict[str, list[Card]] = defaultdict(list)  # those with a frame
        for card in self.cards:
            if card.group:
                self.groups[card.group].append(card)
        self._route()
        self._place_ends()
        self._place_rows()
        self._place_columns()
        for link in self.links:
            self._finish(link)

    def _route(self) -> None:
        """Decide which sides of the cards each line meets, and where it turns."""
        gutters, channels = Counter[int](), Counter[int]()  # how many lines each has
        for link in self.links:
            card, to_card = (self.cards[end.card] for end in link.ends)
            column, to_column = card.column, to_card.column
            if column == to_column:
                # Not around the outside, and else where there are fewer lines.
                is_right = column < self.columns - 1 and gutters[column + 1] <= gutters[column]
                side = 1 if column == 0 or is_right else -1
                link.source.side = link.target.side = side
            else:
                side = 1 if column < to_column else -1
                link.source.side, link.target.side = side, -side
            first = column + (link.source.side > 0)
            last = to_column + (link.target.side > 0)
            ways = -link.source.side, -link.target.side
            if first == last:
                link.turns = [_Turn(first, ways)]
            else:
                link.turns = [_Turn(first, (ways[0], side)), _Turn(last, (-side, ways[1]))]

                detours = [
                    sum(abs(channel - 0.5 - row) for row in (card.row, to_card.row))
                    + 0.1 * channels[channel]
                    for channel in range(self.rows + 1)
                ]
                link.channel = detours.index(min(detours))
                channels[link.channel] += 1
            for turn in link.turns:
                gutters[turn.gutter] += 1

    def _place_ends(self) -> None:
        """How far below the top of its card each line starts and ends."""
        shared: dict[tuple[int, int, float | None], list[LinkEnd]] = defaultdict(list)
        for number, link in enumerate(self.links):
            for which, (end, other) in enumerate((link.ends, link.ends[::-1])):
                row, to_row = self.cards[end.card].row, self.cards[other.card].row
                heading = to_row if link.channel is None else link.channel - 0.5
                # Lines that turn back to the same side are inside each other.
                nested = end.side == other.side and heading < row
                end.order = heading, -number if nested else number, which
                shared[end.card, end.side, end.anchor].append(end)
        for (card, _, anchor), ends in shared.items():
            ends.sort(key=lambda end: end.order)
            if anchor is None:
                height = self.cards[card].height
                middle, step = height / 2, min(_MAX_SPREAD, (height - 16) / len(ends))
            else:
                middle, step = anchor, _ROW_SPREAD / max(1, len(ends) - 1)
            for number, end in enumerate(ends):
                end.y = middle + (number - (len(ends) - 1) / 2) * step
        for link in self.links:
            if len(link.turns) == 1 and link.source.side != link.target.side:
                self._straighten(link, shared)

    def _straighten(self, link: Link, shared: dict[tuple, list[LinkEnd]]) -> None:
        """Move one end of a line between neighbors to the height of the other, if it can."""
        for end, other in (link.ends, link.ends[::-1]):
            card, to_card = self.cards[end.card], self.cards[other.card]
            if card.row != to_card.row or end.anchor is not None:
                continue
            y = other.y + self.stagger * (to_card.column % 2 - card.column % 2)
            beside = [one for one in shared[end.card, end.side, None] if one is not end]
            if 12 <= y <= card.height - 12 and all(
                abs(one.y - y) >= _MIN_SPREAD and (one.y < y) == (one.y < end.y) for one in beside
            ):
                end.y = y
                return

    def _place_rows(self) -> None:
        framed = [[card.row for card in cards] for cards in self.groups.values()]
        y: float = _MARGIN
        for row in range(self.rows + 1):
            members = [link for link in self.links if link.channel == row]
            # Two lines that turn in the same gutter need tracks of their own.
            gutters = [[turn.gutter for turn in link.turns] for link in members]
            tracks = _pack([(min(ends), max(ends) + 0.5) for ends in gutters])
            count = max(tracks, default=-1) + 1
            room = (count + 1) * _TRACK if count else 0
            if 0 < row < self.rows:
                room = max(room, _MIN_CHANNEL)
            first = y + (room - (count - 1) * _TRACK) / 2
            for link, track in zip(members, tracks, strict=True):
                link.turns[0].end = link.turns[1].start = first + track * _TRACK
            y += room
            if row == self.rows:
                break
            if any(min(rows) == row for rows in framed):
                y += _FRAME_PAD + _FRAME_HEADER
            inside = [card for card in self.cards if card.row == row]
            for card in inside:
                card.y = y + self.stagger * (card.column % 2)
            y = max(card.y + card.height for card in inside)
            if any(max(rows) == row for rows in framed):
                y += _FRAME_PAD
        self.height = y + _MARGIN
        for link in self.links:
            for end in link.ends:
                end.y += self.cards[end.card].y
            link.turns[0].start, link.turns[-1].end = link.source.y, link.target.y
            link.labelled.label_width = pill_width(link.label)

    def _place_columns(self) -> None:
        x: float = _MARGIN
        beside: dict[_Cell, list[LinkEnd]] = defaultdict(list)
        for link in self.links:
            for end in link.ends:
                beside[self.cards[end.card].column, end.side].append(end)
        for gutter in range(self.columns + 1):
            # Nothing is written beside a gutter without cards on that side.
            before = self._place_tags(beside[gutter - 1, 1]) if gutter > 0 else 0
            after = self._place_tags(beside[gutter, -1]) if gutter < self.columns else 0
            turns = [turn for link in self.links for turn in link.turns if turn.gutter == gutter]
            widths = self._place_tracks(turns)
            size = before + sum(widths) + after if turns else 0
            if 0 < gutter < self.columns:
                size = max(size, _MIN_GUTTER)
            first = x + before + (size - before - after - sum(widths)) / 2
            for turn in turns:
                turn.x = first + sum(widths[: turn.track]) + widths[turn.track] / 2
            x += size
            if gutter == self.columns:
                break
            inside = [card for card in self.cards if card.column == gutter]
            width = max(card.width for card in inside)
            for card in inside:
                card.x, card.width = x, width
            x += width
        self.width = x + _MARGIN
        for link in self.links:
            for end in link.ends:
                end.tag_x = self._edge(end) + end.side * end.tag_x

    def _edge(self, end: LinkEnd) -> float:
        card = self.cards[end.card]
        return card.x + card.width if end.side > 0 else card.x

    def _place_tags(self, ends: Sequence[LinkEnd]) -> float:
        """How far the tags beside some cards reach; ``tag_x`` is still from the card."""
        tagged = sorted((end for end in ends if end.tag), key=lambda end: end.y)
        above, below = self.tag_reach
        slots = _pack([(end.y - above, end.y + below) for end in tagged])
        reach: float = _TAG_GAP
        for slot in range(max(slots, default=-1) + 1):
            inside = [end for end, number in zip(tagged, slots, strict=True) if number == slot]
            for end in inside:
                end.tag_x = reach + end.tag / 2
            reach += max(end.tag for end in inside) + _TAG_GAP
        return max(_SIDE, reach)

    def _place_tracks(self, turns: Sequence[_Turn]) -> list[float]:
        """Give the turns of a gutter tracks with few crossings; return their widths."""
        order: list[_Turn] = []
        for turn in turns:
            # The cost of each place for this turn in the order.
            costs = [sum(_cost(turn, other) for other in order)]
            for other in order:
                costs.append(costs[-1] - _cost(turn, other) + _cost(other, turn))
            order.insert(costs.index(min(costs)), turn)
        widths: list[float] = []
        for place, turn in enumerate(order):
            low, high = turn.reach
            for other in order[:place]:
                cost = _cost(other, turn)
                self.overlaps += cost // _OVERLAP
                is_free = other.reach[1] + 6 < low or high + 6 < other.reach[0]
                if not is_free or cost != _cost(turn, other):
                    turn.track = max(turn.track, other.track + 1)
            widths += [_TRACK] * (turn.track + 1 - len(widths))
            if turn.label_width:
                widths[turn.track] = max(widths[turn.track], turn.label_width + 10)
        return widths

    def _finish(self, link: Link) -> None:
        link.points = [
            (self._edge(link.source), link.source.y),
            *(point for t in link.turns for point in ((t.x, t.start), (t.x, t.end))),
            (self._edge(link.target), link.target.y),
        ]
        turn = link.labelled
        low, high = turn.span
        middle = (low + high) / 2
        behind = [
            y
            for other in self.links
            for passing in other.turns
            if passing.gutter == turn.gutter
            for y, way in passing.stubs
            if (turn.x - passing.x) * way > 0
        ]
        # Beside the lines that pass if there is room, and else near the middle.
        options = [middle, *(low + 8 + step for step in range(int(max(-1, high - low - 16)) + 1))]

        def rank(option: float) -> tuple[float, float]:
            return -min([12.0, *(abs(option - y) for y in behind)]), abs(option - middle)

        link.label_at = turn.x, min(options, key=rank)

    def frames(self) -> list[Card]:
        """The frame of each group."""
        found = []
        for group, cards in self.groups.items():
            left = min(card.x for card in cards) - _FRAME_PAD
            top = min(card.y for card in cards) - _FRAME_PAD - _FRAME_HEADER
            right = max(card.x + card.width for card in cards) + _FRAME_PAD
            bottom = max(card.y + card.height for card in cards) + _FRAME_PAD
            found.append(Card(right - left, bottom - top, group, left, top))
        return found


def lay_out(cards: list[Card], links: list[Link], tag_reach: tuple[float, float]) -> CardLayout:
    """Place all cards and links, so that no line lies on another if that is possible.

    ``tag_reach`` is how far the tags at the ends of a line reach above and below it.
    """
    _place(cards, links)
    layouts = []
    for stagger in _STAGGERS:
        layouts.append(CardLayout(*copy.deepcopy((cards, links)), stagger, tag_reach))
        if not layouts[-1].overlaps:
            break
    return min(layouts, key=lambda layout: layout.overlaps)


def mono_room(text: str) -> float:
    """The width of ``text`` in the 11px mono font: a pill without its padding, rounded up."""
    return max(0, pill_width(clean_text(text)) - 13)


def draw_rect(style: str, x: float, y: float, width: float, height: float, radius: int = 0) -> str:
    rounded = f' rx="{radius}"' if radius else ""
    return (
        f'<rect class="{style}" x="{num(x)}" y="{num(y)}" width="{num(width)}" '
        f'height="{num(height)}"{rounded}/>'
    )


def draw_mono(text: str, x: float, y: float, style: str = "", anchor: str = "") -> str:
    """``text``, already shortened, in the 11px mono font."""
    more = f' text-anchor="{anchor}"' if anchor else ""
    style = f"d-mono {style}".strip()
    return f'<text class="{style}" x="{num(x)}" y="{num(y)}"{more}>{escape_text(text)}</text>'


def band(card: Card, height: float, style: str) -> str:
    return (
        f'<path class="{style}" d="M{num(card.x)} {num(card.y)}h{num(card.width)}v{num(height)}'
        f'h{num(-card.width)}z"/>'
    )


# -- Entities --------------------------------------------------------------

_HEADER = 48
_FIELD, _BODY_PADDING = 20, 8
_PADDING = 12
_WIDTHS = (208, 320)  # the least and the most
_FIELD_TEXT, _TYPE_TEXT = 190, 110
_LABEL_TEXT = 130
_ROLES = {"pk": "# ", "fk": "→ ", "attribute": ""}


def _field_text(item: DataModelField) -> str:
    return _ROLES[item.role] + fit_mono(item.name, _FIELD_TEXT)


def _entity_card(entity: DataModelEntity) -> Card:
    least, most = _WIDTHS
    # The name is cut off at ``most``, but a field and its type are not.
    width = max(least, min(most, text_width(clean_text(entity.name), 15) + 2 * _PADDING))
    for item in entity.fields:
        hint = mono_room(fit_mono(item.type_hint, _TYPE_TEXT))
        room = mono_room(_field_text(item)) + (hint + 16 if hint else 0)
        width = max(width, room + 2 * _PADDING)
    body = len(entity.fields) * _FIELD + 2 * _BODY_PADDING if entity.fields else 0
    return Card(math.ceil(width), _HEADER + body)


# A cardinality has an outline in the color of the paper, for the lines that pass behind it.
_CSS = """
.canvas-card .e-band { fill: var(--paper-alt); stroke: var(--rule-solid); stroke-width: 1; }
.canvas-card .d-focal .e-band { fill: var(--focus); stroke: var(--focus-edge); }
.canvas-card .e-field { fill: var(--ink); }
.canvas-card .e-pk { font-weight: 600; }
.canvas-card .e-cardinality { font-weight: 600; fill: var(--ink); stroke: var(--paper);
  stroke-width: 3; paint-order: stroke; }
"""


def render_data_model_panel(diagram: DataModelDiagram, *, in_report: bool = False) -> str:
    """``diagram`` as an HTML fragment, for a page with the CSS variables of a profile.

    ``in_report`` adds what the script of the report needs.
    """
    numbers = {entity.id: number for number, entity in enumerate(diagram.entities)}
    links = [
        Link(
            LinkEnd(numbers[item.source], tag=mono_room(item.source_cardinality)),
            LinkEnd(numbers[item.target], tag=mono_room(item.target_cardinality)),
            fit_mono(item.label, _LABEL_TEXT),
        )
        for item in diagram.relations
    ]
    layout = lay_out([_entity_card(entity) for entity in diagram.entities], links, (15, 1))
    parts, pills = [], []
    for relation, link in zip(diagram.relations, layout.links, strict=True):
        cardinalities = (
            (link.source, relation.source_cardinality),
            (link.target, relation.target_cardinality),
        )
        name = " to ".join(f"{diagram.entities[end.card].name} ({n})" for end, n in cardinalities)
        if relation.label:
            name += f": {relation.label}"
        ends = node_ends(link.source.card, link.target.card) if in_report else ""
        path = "L".join(f"{num(x)} {num(y)}" for x, y in link.points)
        tags = "".join(
            draw_mono(n, end.tag_x, end.y - 5, "e-cardinality", "middle")
            for end, n in cardinalities
        )
        parts.append(
            f'<g class="e-relation"{ends}><title>{escape_text(name)}</title>'
            f'<path class="d-line" d="M{path}"/>{tags}</g>'
        )
        if pill := draw_pill(link.label, *link.label_at):
            pills.append(f"<g{ends}>{pill}</g>")
    parts += pills
    parts += [
        _entity_svg(entity, card, number if in_report else None)
        for number, (entity, card) in enumerate(zip(diagram.entities, layout.cards, strict=True))
    ]
    legend = "Legend · Line ends carry cardinality"
    css, swatches = EYEBROW_CSS + _CSS, _swatches(diagram)
    panel = diagram_panel(css, "Data model", layout.width, layout.height, parts, legend, swatches)
    return with_note(panel, diagram.note)


def _entity_svg(entity: DataModelEntity, card: Card, number: int | None) -> str:
    left, right = card.x + _PADDING, card.x + card.width - _PADDING
    parts = [
        open_node("d-focal" if entity.focal else "d-plain", entity.name, entity.area, number),
        draw_rect("d-box", card.x, card.y, card.width, card.height),
        band(card, _HEADER, "e-band"),
        draw_mono("ENTITY", left, card.y + 18, "d-eyebrow"),
        f'<text class="d-title" x="{num(left)}" y="{num(card.y + 37)}">'
        f"{fit_text(entity.name, right - left, 15)}</text>",
    ]
    y = card.y + _HEADER + _BODY_PADDING + 14
    for item in entity.fields:
        parts.append(draw_mono(_field_text(item), left, y, f"e-field e-{item.role}"))
        if hint := fit_mono(item.type_hint, _TYPE_TEXT):
            parts.append(draw_mono(hint, right, y, "e-type", "end"))
        y += _FIELD
    return "".join([*parts, "</g>"])


def _swatches(diagram: DataModelDiagram) -> list[Swatch]:
    shape = draw_rect("d-box", 1, 1, 22, 12)
    swatches = [
        shape_swatch(style, shape, text)
        for focal, style, text in ((False, "d-plain", "Entity"), (True, "d-focal", "Focal entity"))
        if any(entity.focal == focal for entity in diagram.entities)
    ]
    roles = {item.role for entity in diagram.entities for item in entity.fields}
    for role, text in (("pk", "Primary key"), ("fk", "Foreign key")):
        if role in roles:
            mark = draw_mono(_ROLES[role].strip(), 12, 11, f"e-field e-{role}", "middle")
            swatches.append(shape_swatch(f"e-mark-{role}", mark, text))
    if diagram.relations:
        line = '<path class="d-line" d="M0 6L28 6"/>'
        swatches.append(Swatch("e-relation", 28, 12, line, "Relationship"))
    return swatches
