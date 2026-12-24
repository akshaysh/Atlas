"""Draw a :class:`SystemMap` as the layered map: an HTML fragment.

``layout_map`` places the cards and lines, and ``render_map`` draws them. The content
of the map is worked out in ``system_map`` and never changed here. The look comes from
the CSS variables of a design profile, which this module never sees, so that the same
map gives the same text in every profile.

All names, roles and paths come from the analyzed repository and are therefore
untrusted: each one is escaped where it is written into the markup.

Lines need no search for a way around the cards. The map only draws connections to
the next row and between neighbours, so every line fits into the gap between two rows,
the channel, or into the gap between two cards.
"""

from __future__ import annotations

import html
import math
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

from repo_atlas.assets import icon_html
from repo_atlas.system_map import Area, Band, Connection, SystemMap

# Every measurement is in pixels, and those of the layout are on a 4px grid.
_GRID = 4
_WIDTH = 1440
_MARGIN = 72
_BAND_WIDTH = 168
_LEFT, _RIGHT = 264, _WIDTH - _MARGIN  # where the cards may stand
_TEXT_WIDTH = _WIDTH - 2 * _MARGIN

_CARD_WIDTH = 336
_FOUNDATION_WIDTH = 528  # wide enough for the reach to stand beside the text
_CARD_PADDING = 20
_CARD_BORDER = 2  # at most, on each side; a thicker one takes its place from the padding
_MIN_CARD_HEIGHT = 104
_REACH_WIDTH = 144
_GAP = 48
_WIDE_GAP = 96  # between two cards, where there is room for it
_CARDS_PER_ROW = 4

_FRAME_SIDE, _FRAME_TOP, _FRAME_BOTTOM = 24, 36, 24

_LANE = 16  # between the horizontal parts of two lines
_PORT_MARGIN = 16  # from the corner of a card to the nearest line
_PORT_GAP = 48  # between the ends of two lines at one card, with a number in between
_START_GAPS = (16, 12, 8)  # between two vertical parts, the best one first

# Arrowhead sizes for the three line widths: length and half its breadth.
_HEADS = {1: (8, 4), 2: (12, 6), 3: (16, 8)}

_ELLIPSIS = "…"
_MONO_EM = 0.6
_HINT_CHARS = 72  # about two lines of a card


# -- Text ------------------------------------------------------------------


def _clean(text: str) -> str:
    """Collapse ``text`` to one line of printable characters."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def _escape(text: str) -> str:
    return html.escape(_clean(text))


def _char_em(char: str) -> float:
    """About how wide ``char`` is in a body font, as a part of the font size.

    The profile's font is not known here. These are the widths of semibold Segoe UI,
    rounded up; the style sheet cuts off what is wider still.
    """
    if unicodedata.combining(char):
        return 0
    if unicodedata.east_asian_width(char) in "WF":
        return 1.1
    if char in "ijl|!'.,:;`I ()[]{}-/\\\"ftr":
        return 0.36
    if char in "mwMW@%…—&":
        return 0.95
    if char.isupper():
        return 0.68
    return 0.55


def _text_width(text: str, size: float) -> float:
    return size * sum(map(_char_em, text))


def _mono_width(text: str) -> float:
    """The width of ``text`` in the 12px mono font."""
    return 12 * _MONO_EM * sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def _line_count(text: str, width: float, size: float) -> int:
    """How many lines ``text`` takes when it wraps, also inside words that are too long."""
    lines, used = 1, 0.0
    for word in text.split():
        needed = _text_width(word, size)
        space = _text_width(" ", size) if used else 0
        if used + space + needed <= width:
            used += space + needed
            continue
        if used:
            lines, used = lines + 1, 0.0
        for char in word:
            step = _text_width(char, size)
            if used + step > width:
                lines, used = lines + 1, 0.0
            used += step
    return lines


def _shorten(text: str, fits: Callable[[str], bool], start: float = 0.5) -> str:
    """``text``, with as many words of its middle left out as it takes until it ``fits``.

    ``start`` is the part of what is kept that comes from the start of the text; with 1,
    only the end is left out. A word is cut only if there is no room for the first one;
    if there is just room for that word, it stands without an ellipsis.
    """
    if fits(text):
        return text
    words = text.split()
    keep = _most(len(words) - 1, lambda count: fits(_without_words(words, count, start)))
    if keep:
        return _without_words(words, keep, start)
    if len(words) > 1:
        first = words[0].rstrip(" ,;:.") or words[0]
        if fits(first):
            return first
    return _shorten_word(text, fits, start if len(words) == 1 else 1)


def _shorten_word(text: str, fits: Callable[[str], bool], start: float) -> str:
    """Like ``_shorten``, but by characters, for text that is one word or a path."""
    if fits(text):
        return text
    keep = _most(len(text) - 1, lambda count: fits(_without_middle(text, count, start)))
    return _without_middle(text, keep, start)


def _most(high: int, fits: Callable[[int], bool]) -> int:
    """The highest number up to ``high`` that ``fits``, or 0."""
    low = 0
    while low < high:
        middle = (low + high + 1) // 2
        if fits(middle):
            low = middle
        else:
            high = middle - 1
    return low


def _without_words(words: list[str], keep: int, start: float) -> str:
    before = math.ceil(keep * start)
    first, last = " ".join(words[:before]), " ".join(words[len(words) - (keep - before) :])
    return f"{first} {_ELLIPSIS} {last}" if last else first.rstrip(" ,;:.") + _ELLIPSIS


def _without_middle(text: str, keep: int, start: float) -> str:
    before = int(keep * start)
    return text[:before] + _ELLIPSIS + text[len(text) - (keep - before) :]


def _shorten_path(path: str, width: float) -> str:
    """A path for the mono font. Most of what is kept is its end, the file name."""
    return _shorten_word(_clean(path), lambda text: _mono_width(text) <= width, start=0.3)


def _number(count: int, noun: str) -> str:
    return f"{count:,} {noun}" + ("" if count == 1 else "s")


def _join(names: Iterable[str]) -> str:
    *most, last = names
    return f"{', '.join(most)} and {last}" if most else last


# -- Layout ----------------------------------------------------------------


@dataclass(frozen=True)
class MapCard:
    area: str
    x: int
    y: int
    width: int
    height: int
    kind: str = field(default="", repr=False)  # further CSS classes
    content: str = field(default="", repr=False)  # HTML, measured to fit

    @property
    def right(self) -> int:
        return self.x + self.width


@dataclass(frozen=True)
class MapLine:
    """One arrow. It may stand for several connections that are joined at a frame."""

    sources: tuple[str, ...]
    targets: tuple[str, ...]
    imports: int
    points: tuple[tuple[int, int], ...]
    label: tuple[int, int]  # where its number is: the left end, or the center if level
    tangled: bool = False

    @property
    def name(self) -> str:
        return (
            f"From {_join(self.sources)} to {_join(self.targets)}, "
            f"{_number(self.imports, 'import')}"
        )


@dataclass(frozen=True)
class MapBand:
    name: str
    note: str
    y: int
    rule_y: int
    foundation: bool


@dataclass(frozen=True)
class MapFrame:
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class MapLayout:
    width: int
    height: int
    cards: tuple[MapCard, ...]
    lines: tuple[MapLine, ...]
    bands: tuple[MapBand, ...] = ()
    frames: tuple[MapFrame, ...] = ()
    title: str = ""  # shortened to fit
    title_lines: int = 1
    sentence_y: int = 0
    footer_y: int = 0

    def to_dict(self) -> dict:
        """Return a fresh, JSON-serializable dict (tuples become lists)."""
        return {
            "width": self.width,
            "height": self.height,
            "cards": [
                {
                    "area": card.area,
                    "x": card.x,
                    "y": card.y,
                    "width": card.width,
                    "height": card.height,
                }
                for card in self.cards
            ],
            "lines": [
                {
                    "sources": list(line.sources),
                    "targets": list(line.targets),
                    "imports": line.imports,
                    "points": [list(p) for p in line.points],
                }
                for line in self.lines
            ],
        }


@dataclass
class _Node:
    """What a line can start or end at: a card, or the frame around a tangle."""

    names: tuple[str, ...]
    x: int
    width: int
    top: int = 0
    bottom: int = 0

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def center(self) -> int:
        return self.x + self.width // 2


@dataclass
class _Link:
    """The connections from one node to another in the next row, as one line."""

    source: _Node
    target: _Node
    connections: list[Connection]
    start: int = 0  # x where it leaves the source
    end: int = 0  # x where it reaches the target
    lane: int = 0

    @property
    def low(self) -> int:
        return min(self.start, self.end)

    @property
    def high(self) -> int:
        return max(self.start, self.end)


def _snap(value: float) -> int:
    """``value`` rounded down to the grid."""
    return int(value // _GRID) * _GRID


def _up(value: float) -> int:
    """``value`` rounded up to the grid."""
    return -_snap(-value)


def layout_map(system_map: SystemMap, hints: Mapping[str, str] | None = None) -> MapLayout:
    """Place the cards and lines of ``system_map``. For ``hints``, see ``render_map``."""
    hints = hints or {}
    areas = {area.name: area for area in system_map.areas}
    connections = [c for c in system_map.connections if c.drawn]
    tangle_of = {name: tangle for tangle in system_map.tangles for name in tangle}

    title, title_lines, sentence_y, bottom = _place_header(system_map)
    cards: list[MapCard] = []
    lines: list[MapLine] = []
    bands: list[MapBand] = []
    frames: list[MapFrame] = []
    above: list[_Node] = []  # the nodes of the row above
    for band in _all_bands(system_map):
        rule_y = bottom + 24
        band_y = 0
        for row in band.rows:
            foundation = row[0] in system_map.foundations
            nodes, places, width = _place_row(row, system_map.tangles, foundation)
            links = _links(above, nodes, connections)
            lanes = _route(links)
            channel = bottom + 24
            top = channel + (lanes * _LANE + 44 if links else 24)
            card_top = top + (_FRAME_TOP if len(nodes) < len(row) else 0)

            contents = []
            for name in row:
                framed = any(name in node.names and len(node.names) > 1 for node in nodes)
                contents.append(
                    _card_content(
                        areas[name],
                        system_map,
                        width,
                        foundation,
                        tangled=name in tangle_of and not framed,
                        hint=hints.get(name, ""),
                    )
                )
            height = max(_MIN_CARD_HEIGHT, *(needed for _, needed in contents))
            for name, (content, _) in zip(row, contents, strict=False):
                kind = " focus" if name == system_map.focus else ""
                if foundation:
                    kind += " foundation wide" if width == _FOUNDATION_WIDTH else " foundation"
                cards.append(MapCard(name, places[name], card_top, width, height, kind, content))
            for node in nodes:
                node.top, node.bottom = card_top, card_top + height
                if len(node.names) > 1:
                    node.top -= _FRAME_TOP
                    node.bottom += _FRAME_BOTTOM
                    frames.append(MapFrame(node.x, node.top, node.width, node.bottom - node.top))

            lines += [_down_line(link, channel, lanes, tangle_of) for link in links]
            lines += _side_lines(row, nodes, cards[-len(row) :], connections, tangle_of)
            band_y = band_y or top
            bottom = max(node.bottom for node in nodes)
            above = nodes
        # A long note may need more room than the cards beside it.
        bottom = max(
            bottom,
            band_y
            + 20
            * sum(
                _line_count(_clean(text), _BAND_WIDTH, 14)
                for text in (band.name, band.note)
                if text
            ),
        )
        bands.append(MapBand(band.name, band.note, band_y, rule_y, foundation))

    footer_y = bottom + (40 if bands else 72)  # an empty map has a line of text instead
    footer = sum(
        20 * _line_count(_clean(f"{heading} {text}"), _TEXT_WIDTH, 13)
        for heading, text in _footer(system_map, hints)
    )
    return MapLayout(
        _WIDTH,
        _up(footer_y + footer + 48),
        tuple(cards),
        tuple(lines),
        tuple(bands),
        tuple(frames),
        title,
        title_lines,
        sentence_y,
        footer_y,
    )


def _place_header(system_map: SystemMap) -> tuple[str, int, int, int]:
    """The title that fits, its number of lines, the y of the sentence and the end."""

    # Display fonts are wider than body fonts.
    def count(text: str) -> int:
        return _line_count(text, _TEXT_WIDTH, 40 * 1.3)

    title = _shorten(_clean(system_map.title), lambda text: count(text) <= 2)
    sentence_y = 48 + 48 * count(title) + 8
    bottom = sentence_y - 8
    if system_map.sentence:
        bottom = sentence_y + 28 * _line_count(_clean(system_map.sentence), 760, 20)
    return title, count(title), sentence_y, bottom


def _all_bands(system_map: SystemMap) -> list[Band]:
    """The bands, and one more for the foundations that are in none."""
    placed = {name for band in system_map.bands for name in band.areas}
    loose = [name for name in system_map.foundations if name not in placed]
    bands = list(system_map.bands)
    if loose:
        bands.append(
            Band(
                "Foundations",
                "",
                tuple(
                    tuple(loose[start : start + _CARDS_PER_ROW])
                    for start in range(0, len(loose), _CARDS_PER_ROW)
                ),
            )
        )
    return bands


def _place_row(
    row: tuple[str, ...], tangles: tuple[tuple[str, ...], ...], foundation: bool
) -> tuple[list[_Node], dict[str, int], int]:
    """The nodes of a row, the x of each card, and the width of all of them."""
    groups: list[tuple[str, ...]] = []
    for name in row:
        tangle = next((t for t in tangles if name in t and set(t) <= set(row)), (name,))
        if not groups or name not in groups[-1]:
            groups.append(tuple(n for n in row if n in tangle))

    count = len(row)
    gap = _WIDE_GAP if count == 2 and not foundation else _GAP
    sides = 2 * _FRAME_SIDE * sum(len(group) > 1 for group in groups)
    widest = _FOUNDATION_WIDTH if foundation and count <= 2 else _CARD_WIDTH
    width = min(widest, _snap((_RIGHT - _LEFT - (count - 1) * gap - sides) / count))

    x = _snap((_LEFT + _RIGHT - count * width - (count - 1) * gap - sides) / 2)
    nodes, places = [], {}
    for group in groups:
        side = _FRAME_SIDE if len(group) > 1 else 0
        node = _Node(group, x, 2 * side + len(group) * (width + gap) - gap)
        nodes.append(node)
        for index, name in enumerate(group):
            places[name] = x + side + index * (width + gap)
        x = node.right + gap
    return nodes, places, width


# -- Lines -----------------------------------------------------------------


def _links(above: list[_Node], nodes: list[_Node], connections: list[Connection]) -> list[_Link]:
    links = []
    for source in above:
        for target in nodes:
            joined = [
                c for c in connections if c.source in source.names and c.target in target.names
            ]
            if joined:
                links.append(_Link(source, target, joined))
    return links


def _route(links: list[_Link]) -> int:
    """Choose where the lines of one channel run. Returns the number of lanes.

    No two vertical parts share an x, and two horizontal parts share a lane only
    side by side, so no line lies on another. Lines may still cross.
    """
    for target in {id(link.target): link.target for link in links}.values():
        _set_ends(target, [link for link in links if link.target is target])
    bent = []
    for link in links:
        source = link.source
        if source.x + _PORT_MARGIN <= link.end <= source.right - _PORT_MARGIN:
            link.start = link.end
        else:
            bent.append(link)
    used = {link.end for link in links}
    for link in bent:
        link.start = _choose_start(link, links, bent, used)
        used.add(link.start)

    order: list[_Link] = []  # from the highest lane to the lowest
    for link in bent:
        costs = [
            sum(_crossings(other, link) for other in order[:position])
            + sum(_crossings(link, other) for other in order[position:])
            for position in range(len(order) + 1)
        ]
        order.insert(costs.index(min(costs)), link)
    for index, link in enumerate(order):
        link.lane = 1 + max(
            (
                other.lane
                for other in order[:index]
                if link.low - _LANE < other.high and other.low - _LANE < link.high
            ),
            default=0,
        )
    return max((link.lane for link in order), default=0)


def _set_ends(target: _Node, incoming: list[_Link]) -> None:
    """Spread the ends of ``incoming`` over ``target``, straight below their sources
    where that is possible.
    """
    first, last = target.x + _PORT_MARGIN, target.right - _PORT_MARGIN
    position = first
    incoming.sort(key=lambda link: link.source.center)
    for link in incoming:
        low = max(first, link.source.x + _PORT_MARGIN)
        high = min(last, link.source.right - _PORT_MARGIN)
        ideal = target.center
        if low <= high and not low <= ideal <= high:
            ideal = (low + high) // 2
        link.end = position = max(_snap(ideal), position)
        position += _PORT_GAP
    for link in reversed(incoming):
        link.end = min(link.end, _snap(last))
        last = link.end - _PORT_GAP


def _choose_start(link: _Link, links: list[_Link], bent: list[_Link], used: set[int]) -> int:
    """A free x at the bottom of the source, in the order of the ends of its lines."""
    source = link.source
    siblings = sorted(
        (other for other in links if other.source is source), key=lambda other: other.end
    )
    ideal = source.x + source.width * (siblings.index(link) + 1) // (len(siblings) + 1)
    placed = [other for other in siblings if other not in bent or other.start]

    def cost(x: int) -> tuple[int, int, int]:
        wrong_side = sum((other.start < x) != (other.end < link.end) for other in placed)
        return wrong_side, abs(x - ideal), x

    for gap in _START_GAPS:
        free = [
            x
            for x in range(source.x + _PORT_MARGIN, source.right - _PORT_MARGIN + 1, _GRID)
            if all(abs(x - other) >= gap for other in used)
        ]
        if free:
            break
    return min(free, key=cost)


def _crossings(upper: _Link, lower: _Link) -> int:
    """How often two bent lines cross if ``upper`` has the higher lane."""
    return (upper.low < lower.start < upper.high) + (lower.low < upper.end < lower.high)


def _line(
    connections: list[Connection],
    points: list[tuple[int, int]],
    label: tuple[int, int],
    tangle_of: dict[str, tuple[str, ...]],
) -> MapLine:
    first = connections[0]
    return MapLine(
        tuple(dict.fromkeys(c.source for c in connections)),
        tuple(dict.fromkeys(c.target for c in connections)),
        sum(c.imports for c in connections),
        tuple(points),
        label,
        first.source in tangle_of and tangle_of[first.source] == tangle_of.get(first.target),
    )


def _down_line(
    link: _Link, channel: int, lanes: int, tangle_of: dict[str, tuple[str, ...]]
) -> MapLine:
    points = [(link.start, link.source.bottom)]
    if link.start != link.end:
        y = channel + link.lane * _LANE
        points += [(link.start, y), (link.end, y)]
    points.append((link.end, link.target.top - 1))
    # Nothing but the ends of lines is below the lanes, so no line crosses a number.
    return _line(link.connections, points, (link.end + 8, channel + lanes * _LANE + 16), tangle_of)


def _side_lines(
    row: tuple[str, ...],
    nodes: list[_Node],
    cards: list[MapCard],
    connections: list[Connection],
    tangle_of: dict[str, tuple[str, ...]],
) -> list[MapLine]:
    """The lines between neighbours in a row."""
    node_of = {name: node for node in nodes for name in node.names}
    lines = []
    for left, right in zip(cards, cards[1:], strict=False):
        between = [c for c in connections if {c.source, c.target} == {left.area, right.area}]
        start, end = left.right, right.x
        if node_of[left.area] is not node_of[right.area]:
            start, end = node_of[left.area].right, node_of[right.area].x
        heights = (32, 72) if len(between) == 2 else (52,)
        for connection, offset in zip(between, heights, strict=False):
            y = left.y + offset
            head, _ = _HEADS[_weight(connection.imports)]
            if connection.source == left.area:
                points, middle = [(start, y), (end - 1, y)], (start + end - head) // 2
            else:
                points, middle = [(end, y), (start + 1, y)], (start + end + head) // 2
            lines.append(_line([connection], points, (middle, y - 12), tangle_of))
    return lines


def _weight(imports: int) -> int:
    """Which of the three line widths stands for this number of imports."""
    return 1 if imports <= 2 else 2 if imports <= 5 else 3


# -- Cards -----------------------------------------------------------------


def _titled(tag: str, kind: str, full: str, shown: str, before: str = "") -> str:
    """Text that may be shortened, here or by the style sheet, with all of it in a title."""
    return f'<{tag} class="{kind}" title="{_escape(full)}">{before}{html.escape(shown)}</{tag}>'


def _card_content(
    area: Area, system_map: SystemMap, width: int, foundation: bool, tangled: bool, hint: str = ""
) -> tuple[str, int]:
    """The HTML inside a card, and the height that the card needs for it."""
    inner = width - 2 * _CARD_PADDING - 2 * _CARD_BORDER
    reach_beside = foundation and width == _FOUNDATION_WIDTH
    if reach_beside:
        inner -= _REACH_WIDTH
    height = 24 + 2 * _CARD_BORDER + 28

    focus = area.name == system_map.focus
    room = inner - (21 if focus else 0)
    name = _shorten(_clean(area.name), lambda text: _text_width(text, 20) <= room)
    parts = [_titled("h4", "name", area.name, name, icon_html("focus", 16) if focus else "")]
    if area.role or hint:
        text, kind = (area.role, "role") if area.role else (hint, "role hint")
        role = _shorten(_clean(text), lambda text: _line_count(text, inner, 14) <= 2, start=1)
        parts.append(_titled("p", kind, text, role))
        height += 20 * _line_count(role, inner, 14)

    path = area.paths[0] if len(area.paths) == 1 else _number(len(area.paths), "path")
    size = f"{_number(area.file_count, 'file')} · {_number(area.line_count, 'line')}"
    rows = [f"{_clean(path)} · {size}"]
    if _mono_width(rows[0]) > inner:
        rows = [_shorten_path(path, inner)]
        rows += [size] if _mono_width(size) <= inner else size.split(" · ")
    parts.append(_titled("p", "evidence", ", ".join(area.paths), rows[0]))
    parts += [f'<p class="evidence">{html.escape(text)}</p>' for text in rows[1:]]
    height += 20 * len(rows)

    if foundation:
        others = len(system_map.areas) - 1
        dots = icon_html("reach-on") * area.used_by + icon_html("reach-off") * (
            others - area.used_by
        )
        beside = " beside" if reach_beside else ""
        parts.append(
            f'<p class="reach{beside}"><span>{dots}</span> '
            f"<span>used by {area.used_by} of {others}</span></p>"
        )
        if not reach_beside:
            reach_width = _text_width(f" used by {area.used_by} of {others}", 13)
            height += 20 if 16 * others + reach_width <= inner else 40
    if tangled:
        parts.append(f'<p class="tangle">{icon_html("tangle")}Tangled</p>')
        height += 20
    if area.files or area.more:
        items = []
        for file in area.files:
            count = f"{file.lines:,}"
            shown = _shorten_path(file.path, inner - _mono_width(count) - 12)
            items.append(
                f'<li>{_titled("span", "path", file.path, shown)} ' f"<span>{count}</span></li>"
            )
        if area.more:
            items.append(f"<li>+{area.more:,} more</li>")
        parts.append(f'<ul class="files">{"".join(items)}</ul>')
        height += 20 + 20 * len(items)
    return "".join(parts), _up(height)


# -- HTML ------------------------------------------------------------------

# Every color, font, radius and line width has to be a variable of the profile.
_CSS = """
.system-map { overflow-x: auto; background: var(--paper); }
.system-map:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.system-map *, .system-map .canvas { box-sizing: border-box; }
.system-map .canvas { position: relative; color: var(--ink); font: 14px/20px var(--font-body); }
.system-map .at { position: absolute; }
.system-map h2, .system-map h3, .system-map h4, .system-map p, .system-map ul { margin: 0;
  padding: 0; font: inherit; overflow-wrap: anywhere; }
.system-map .eyebrow { left: 72px; top: 24px; font-size: 13px; line-height: 16px;
  font-weight: 600; letter-spacing: 0.24em; text-transform: uppercase; color: var(--accent); }
.system-map .totals { right: 72px; top: 24px; color: var(--muted); }
.system-map .title { left: 72px; top: 48px; width: 1296px; overflow: hidden;
  font: 600 40px/48px var(--font-display); letter-spacing: 0.02em; }
.system-map .sentence { left: 72px; width: 760px; font-size: 20px; line-height: 28px; }
.system-map .rule { left: 72px; width: 1296px;
  border-top: var(--stroke-width) solid var(--rule); }
.system-map .rule.foundation { border-color: var(--structure); }
.system-map .band { left: 72px; width: 168px; color: var(--muted); }
.system-map .band h3 { font-weight: 600; color: var(--accent); }
.system-map .frame { border: var(--line-1) dashed var(--danger); border-radius: var(--radius); }
.system-map .frame .tangle { padding: 6px 22px; }
.system-map .tangle { font-weight: 600; color: var(--danger); }
.system-map .card { overflow: hidden; padding: 12px 20px; background: var(--surface);
  border: var(--stroke-width) solid var(--rule-solid); border-radius: var(--radius); }
.system-map .card.foundation { background: var(--paper-alt); border-color: var(--structure); }
.system-map .card.focus { background: var(--focus); border-color: var(--focus-edge); }
.system-map .card[data-area] { cursor: pointer; }
.system-map .card[data-area]:hover { border-color: var(--accent); }
.system-map .card[data-area]:focus-visible { outline: 2px solid var(--accent);
  outline-offset: 2px; }
.system-map .card .name { font-size: 20px; line-height: 28px; font-weight: 600; }
.system-map .role { max-height: 40px; overflow: hidden; }
.system-map .hint { color: var(--muted); }
.system-map .name, .system-map .evidence, .system-map .files .path { overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; }
.system-map .evidence, .system-map .files { font: 12px/20px var(--font-mono);
  color: var(--muted); }
.system-map .files { margin-top: 10px; padding-top: 6px; list-style: none;
  border-top: var(--stroke-width) solid var(--rule); }
.system-map .files li { display: flex; gap: 12px; justify-content: space-between; }
.system-map .reach { font-size: 13px; color: var(--accent); }
.system-map .reach span { display: inline-block; }
.system-map .reach .icon { margin-right: 2px; }
.system-map .reach.beside { position: absolute; right: 20px; top: 16px; text-align: right; }
.system-map .reach.beside span { display: block; }
.system-map .card.wide { padding-right: 164px; }
.system-map .focus .evidence, .system-map .focus .hint, .system-map .focus .files {
  color: var(--on-focus-muted); }
.system-map .focus .files { border-color: var(--focus-edge); }
.system-map .focus .reach, .system-map .focus .tangle { color: var(--ink); }
.system-map .icon { display: inline-block; vertical-align: -2px; margin-right: 5px; }
.system-map .lines { display: block; left: 0; top: 0; pointer-events: none; }
.system-map .line path { fill: none; stroke: var(--structure); }
.system-map .line .head { fill: var(--structure); stroke: none; }
.system-map .line.tangled path { stroke: var(--danger); }
.system-map .line.tangled .head { fill: var(--danger); stroke: none; }
.system-map .w1 path { stroke-width: var(--line-1); }
.system-map .w2 path { stroke-width: var(--line-2); }
.system-map .w3 path { stroke-width: var(--line-3); }
.system-map .line text { font: 13px var(--font-body); fill: var(--muted);
  dominant-baseline: central; }
.system-map .line.tangled text { fill: var(--danger); }
.system-map .legend { margin: 0 72px; font-size: 13px; color: var(--muted); }
.system-map .legend b { font-weight: 600; color: var(--ink); }
"""


def docstring_hints(
    system_map: SystemMap, files: Mapping[str, Iterable[Mapping]]
) -> dict[str, str]:
    """A line for each area without a role, taken from the docstrings in its files.

    ``files`` has the files of each area by its name, as in ``AreaDetailView``: each
    with a ``path``, ``lines`` and a ``doc``. An area without docstrings has no hint.
    """
    hints = {}
    for area in system_map.areas:
        told = [file for file in files.get(area.name, ()) if _clean(file["doc"])]
        if area.role or not told:
            continue
        folder = area.paths[0] if len(area.paths) == 1 and area.paths[0].endswith("/") else None
        package = [
            file["doc"]
            for file in told
            if folder and f"/{file['path']}".endswith(f"/{folder}__init__.py")
        ]
        if package or area.file_count == 1:
            hint = package[0] if package else told[0]["doc"]
        else:
            # The docstring of one file does not speak for the others, so it is named.
            largest = min(told, key=lambda file: (-file["lines"], file["path"]))
            hint = f"{largest['path'].rpartition('/')[2]}: {largest['doc']}"
        # Markup such as :class:`Name` means nothing to a reader of the map.
        hints[area.name] = _cut(re.sub(r"(?::[\w:]+:)?`+([^`]*)`+", r"\1", _clean(hint)))
    return hints


def _cut(text: str) -> str:
    """``text``, ended at a word if it is too long for a hint."""
    if len(text) <= _HINT_CHARS:
        return text
    return text[:_HINT_CHARS].rsplit(" ", 1)[0].rstrip(" ,;:.") + _ELLIPSIS


def render_map(
    system_map: SystemMap, hints: Mapping[str, str] | None = None, *, compact: bool = False
) -> str:
    """``system_map`` as an HTML fragment with its own style sheet.

    It needs the CSS variables of a profile, see ``design.render_tokens_css``. ``hints``
    are shown for the areas without a role, see ``docstring_hints``. Each card has the
    name of its area in ``data-area``, so that the page around the map can react to it.

    ``compact`` is for a page that already has a title. It puts the same map into a frame
    that hides its header and its prose, shrinks it to the width that there is, and
    explains it with one row of swatches. What is not drawn can be opened below them.
    """
    hints = hints or {}
    layout = layout_map(system_map, hints)
    full = _full_map(system_map, hints, layout)
    return _compact_map(full, system_map, layout) if compact else full


def _full_map(system_map: SystemMap, hints: Mapping[str, str], layout: MapLayout) -> str:
    files = sum(area.file_count for area in system_map.areas)
    lines = sum(area.line_count for area in system_map.areas)
    parts = [
        '<p class="at eyebrow">System map</p>',
        f'<p class="at totals">{_number(len(system_map.areas), "area")}, '
        f'{_number(files, "file")}, {_number(lines, "line")}</p>',
        f'<h2 class="at title" style="height:{48 * layout.title_lines + 8}px" '
        f'title="{_escape(system_map.title)}">{html.escape(layout.title)}</h2>',
    ]
    if system_map.sentence:
        parts.append(
            f'<p class="at sentence" style="top:{layout.sentence_y}px">'
            f"{_escape(system_map.sentence)}</p>"
        )
    if not layout.cards:
        parts.append(
            f'<p class="at sentence empty" style="top:{layout.footer_y - 48}px">'
            "No Python files to show.</p>"
        )
    parts += [
        f'<div class="at frame" style="{_box(frame)}">'
        f'<p class="tangle">{icon_html("tangle")}Tangled</p></div>'
        for frame in layout.frames
    ]
    parts.append(
        f'<svg class="at lines" width="{layout.width}" height="{layout.footer_y}" '
        f'viewBox="0 0 {layout.width} {layout.footer_y}">'
    )
    parts += map(_line_svg, layout.lines)
    parts.append("</svg>")

    cards = {card.area: card for card in layout.cards}
    for band, content in zip(layout.bands, _all_bands(system_map), strict=False):
        kind = " foundation" if band.foundation else ""
        note = f"<p>{_escape(band.note)}</p>" if band.note else ""
        parts.append(f'<div class="at rule{kind}" style="top:{band.rule_y}px"></div>')
        parts.append(
            f'<div class="at band" style="top:{band.y}px">'
            f"<h3>{_escape(band.name)}</h3>{note}</div>"
        )
        parts += [
            f'<div class="at card{card.kind}" data-area="{html.escape(card.area)}" '
            f'tabindex="0" role="button" style="{_box(card)}">{card.content}</div>'
            for card in map(cards.__getitem__, content.areas)
        ]
    parts += [
        f'<p class="legend"><b>{heading}</b> {html.escape(text)}</p>'
        for heading, text in _footer(system_map, hints)
    ]
    return "\n".join(
        [
            f"<style>{_CSS}</style>",
            '<div class="system-map" role="region" aria-label="System map" tabindex="0">',
            f'<div class="canvas" style="width:{layout.width}px;min-height:{layout.height}px;'
            f'padding-top:{layout.footer_y}px">',
            *parts,
            "</div>",
            "</div>",
        ]
    )


def _box(box: MapCard | MapFrame) -> str:
    return f"left:{box.x}px;top:{box.y}px;width:{box.width}px;height:{box.height}px"


def _line_svg(line: MapLine) -> str:
    weight = _weight(line.imports)
    length, half = _HEADS[weight]
    x, y = line.points[-1]
    before_x, before_y = line.points[-2]
    if x == before_x:
        end, corners = (x, y - length), ((x - half, y - length), (x + half, y - length))
    else:
        back = x - length if x > before_x else x + length
        end, corners = (back, y), ((back, y - half), (back, y + half))
    # The line stops where the arrowhead begins, or it would show beside the tip.
    path = "L".join(f"{a} {b}" for a, b in (*line.points[:-1], end))
    head = "L".join(f"{a} {b}" for a, b in ((x, y), *corners))
    anchor = "start" if x == before_x else "middle"
    kind = " tangled" if line.tangled else ""
    return (
        f'<g class="line w{weight}{kind}" role="img" aria-label="{_escape(line.name)}">'
        f'<path d="M{path}"/><path class="head" d="M{head}z"/>'
        f'<text x="{line.label[0]}" y="{line.label[1]}" text-anchor="{anchor}">'
        f"{line.imports}</text></g>"
    )


def _footer(system_map: SystemMap, hints: Mapping[str, str]) -> list[tuple[str, str]]:
    """How to read the map, and what is not on it: a heading and a text for each."""
    connections = system_map.connections
    listed = any(area.files or area.more for area in system_map.areas)
    # No color has a name here, as a profile may change it.
    marks = [
        (
            any(c.drawn for c in connections),
            "An arrow points at what an area depends on. The number beside it counts the "
            "imports, and a thicker line means more of them.",
        ),
        (system_map.focus is not None, "The card with the flag is where to start."),
        (
            any(not area.role and hints.get(area.name) for area in system_map.areas),
            "An area that nobody has described shows the first line of a docstring in it.",
        ),
        (
            bool(system_map.tangles),
            "Tangled areas depend on each other, so a change to one can break the others. If "
            "they stand side by side, a dashed frame holds them, and its arrows count for all "
            "of them together.",
        ),
        (
            bool(system_map.foundations),
            "Filled dots count how many of the other areas use a foundation.",
        ),
        (
            listed,
            "The number after a file is its lines of code. Files named __init__.py are "
            "counted, but never listed.",
        ),
        (
            True,
            "Bands run from where the code is entered, at the top, to what the rest stands " "on.",
        ),
    ]
    into, named = _not_drawn(system_map)
    return [
        ("How to read it.", " ".join(text for shown, text in marks if shown)),
        (
            "Left out.",
            f"Files outside the map: {system_map.left_out_files:,}. "
            f"Imports into foundations: {into:,}. "
            f"Connections that are not drawn, with their imports: "
            f"{_clean(', '.join(named)) or 'none'}.",
        ),
    ]


def _not_drawn(system_map: SystemMap) -> tuple[int, list[str]]:
    """The imports into foundations, and every other connection without a line."""
    connections = system_map.connections
    into = sum(c.imports for c in connections if c.target in system_map.foundations)
    return into, [
        f"{c.source} to {c.target} ({c.imports})"
        for c in connections
        if not c.drawn and c.target not in system_map.foundations
    ]


# -- Compact ---------------------------------------------------------------

_CROP_PADDING = 20  # what is left above the first band

# A length cannot be divided by another one in every browser, so the map shrinks in steps
# of 5%. Below the last one its text could not be read, and it scrolls inside the frame.
_ZOOM_STEPS = range(95, 40, -5)

_COMPACT_CSS = """
.map-frame { container-type: inline-size; }
.map-frame .system-map { background: none; }
.map-frame .canvas { min-height: 0 !important; margin: 0 auto; }
.map-frame .eyebrow, .map-frame .totals, .map-frame .title, .map-frame .sentence:not(.empty),
.map-frame .system-map .legend { display: none; }
.map-frame .map-legend { display: flex; gap: 20px; overflow-x: auto; padding: 10px 24px;
  background: var(--paper); border-top: 1px solid var(--rule); white-space: nowrap;
  color: var(--muted); font: 12px/20px var(--font-body); }
.map-frame .map-legend b { font: 600 11px/20px var(--font-mono); letter-spacing: 0.08em;
  text-transform: uppercase; color: var(--ink); }
.map-frame .map-legend span { display: inline-flex; align-items: center; gap: 6px; }
.map-frame .map-legend svg { flex: none; }
.map-frame .map-legend .icon { margin: 0; color: var(--accent); }
.map-frame .key-line { stroke: var(--structure); stroke-width: var(--line-1); }
.map-frame .key-line.thick { stroke-width: var(--line-3); }
.map-frame .key-head { fill: var(--structure); }
.map-frame .key-focus { fill: var(--focus); stroke: var(--focus-edge); }
.map-frame .key-foundation { fill: var(--paper-alt); stroke: var(--structure); }
.map-frame .key-tangle { fill: none; stroke: var(--danger); stroke-dasharray: 4 3; }
.map-frame .undrawn { padding: 10px 24px; background: var(--paper);
  border-top: 1px solid var(--rule); color: var(--muted); font: 13px/20px var(--font-body); }
.map-frame .undrawn summary { cursor: pointer; }
.map-frame .undrawn ul { margin: 8px 0 0; padding: 0 0 0 20px; }
.map-frame .undrawn li { overflow-wrap: anywhere; }
""" + "".join(
    f"@container (max-width: {_WIDTH * (step + 5) // 100 - 1}px) "
    f"{{ .map-frame .canvas {{ zoom: {step / 100:g}; }} }}\n"
    for step in _ZOOM_STEPS
)


def _compact_map(full: str, system_map: SystemMap, layout: MapLayout) -> str:
    # Without its header, the map starts at the first band, and just after its rule.
    crop = (layout.bands[0].rule_y + 24 if layout.bands else layout.footer_y - 48) - _CROP_PADDING
    return "\n".join(
        [
            '<div class="map-frame">',
            f"<style>{_COMPACT_CSS}.map-frame .canvas {{ margin-top: -{crop}px; }}\n</style>",
            full,
            *_swatches(system_map),
            *_undrawn(system_map),
            "</div>",
        ]
    )


def _swatches(system_map: SystemMap) -> list[str]:
    """One row that explains the marks that are on the map."""

    def key(content: str, text: str) -> str:
        return (
            f'<span><svg width="28" height="14" aria-hidden="true">{content}</svg>' f"{text}</span>"
        )

    def box(kind: str) -> str:
        return f'<rect class="key-{kind}" x="2" y="1" width="24" height="12" rx="2"/>'

    keys = []
    if any(c.drawn for c in system_map.connections):
        keys += [
            key(
                '<path class="key-line" d="M0 7L20 7"/>'
                '<path class="key-head" d="M28 7L20 3L20 11z"/>',
                "Depends on",
            ),
            key('<path class="key-line thick" d="M0 7L28 7"/>', "More imports"),
        ]
    if system_map.focus is not None:
        keys.append(key(box("focus"), "Start here"))
    if system_map.tangles:
        keys.append(key(box("tangle"), "Tangled"))
    if system_map.foundations:
        keys += [
            key(box("foundation"), "Foundation"),
            f'<span>{icon_html("reach-on")}Used by an area</span>',
        ]
    return [f'<div class="map-legend"><b>Legend</b>{"".join(keys)}</div>'] if keys else []


def _undrawn(system_map: SystemMap) -> list[str]:
    """What the map leaves out, closed until a reader asks for it."""
    into, named = _not_drawn(system_map)
    items = [_escape(text) for text in named]
    if into:
        items.append(f"Into foundations: {_number(into, 'import')}")
    if system_map.left_out_files:
        items.append(f"Outside the map: {_number(system_map.left_out_files, 'file')}")
    if not items:
        return []
    summary = f"Not drawn: {_number(len(named), 'connection')}" if named else "Not drawn"
    return [
        f'<details class="undrawn"><summary>{summary}</summary>\n<ul>'
        + "".join(f"<li>{item}</li>" for item in items)
        + "</ul></details>"
    ]
