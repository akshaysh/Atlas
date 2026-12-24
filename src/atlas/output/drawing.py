"""Read the diagrams of a report.html or an SVG file: their boxes, lines and texts.

What a shape stands for follows from its class, as Atlas writes it (``d-box``, ``d-pill``,
``a-zone``), and else from where it is: a box around other boxes is a frame, and a small one
beside a line is its label. The content of ``<defs>`` and of a nested ``<svg>`` is left out,
and arcs count as straight lines.
"""

from __future__ import annotations

import html
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

from atlas.common.text import clean_text, mono_width, text_width
from atlas.output.geometry import (
    Box,
    Matrix,
    Point,
    apply,
    bounds,
    length,
    multiply,
    numbers,
    path_lines,
    transform,
)

_LABEL_HEIGHT = 28.0  # of an unclassified box beside a line, at most
_SMALL = 20.0  # an unclassified shape below this size is no node


@dataclass
class Shape:
    role: str  # node | pill | frame | badge, or "" until _set_roles decides
    outline: str  # rect | diamond | ellipse
    box: Box
    radius: float
    group: int  # the nearest <g>, or 0
    order: int
    name: str
    title: str = ""  # of a card of the map, whose text is not in the drawing


@dataclass
class Label:
    text: str
    box: Box
    anchor: Point
    is_title: bool
    order: int


@dataclass
class Line:
    points: list[Point]
    group: int
    name: str


@dataclass
class Diagram:
    name: str
    view: Box
    shapes: list[Shape] = field(default_factory=list)
    labels: list[Label] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)
    heads: list[tuple[int, list[Point]]] = field(default_factory=list)  # with their group

    def of(self, *roles: str) -> list[Shape]:
        return [shape for shape in self.shapes if shape.role in roles]


@dataclass
class _Embedded:
    """An ``<svg>`` in a page, and the cards that the map has as HTML on top of it."""

    markup: str
    cards: list[Shape] = field(default_factory=list)


class _Page(HTMLParser):
    """Finds the diagrams of a page, but not its icons and the swatches of its legends."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.found: list[_Embedded] = []
        self._text = text
        self._lines = [0, *(match.end() for match in re.finditer("\n", text))]
        self._depth = 0
        self._start = 0
        self._wanted = False
        self._is_map = False
        self._map: _Embedded | None = None
        self._naming = False
        self.feed(text)
        self.close()
        if self._depth and self._wanted:
            raise ValueError("an <svg> is not closed")

    def _offset(self) -> int:
        line, column = self.getpos()
        return self._lines[line - 1] + column

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        classes = given.get("class", "").split()
        if tag == "svg":
            self._depth += 1
            if self._depth == 1:
                self._start = self._offset()
                self._wanted = given.get("aria-hidden") != "true" and (
                    "viewbox" in given or {"width", "height"} <= given.keys()
                )
                self._is_map = "lines" in classes
        elif self._map is not None and "card" in classes and "at" in classes:
            style = _declarations(given.get("style", ""))
            left, top, width, height = (
                length(style.get(key)) for key in ("left", "top", "width", "height")
            )
            box = Box(left, top, left + width, top + height)
            name = clean_text(given.get("data-area", "")) or f"card {len(self._map.cards) + 1}"
            self._map.cards.append(Shape("node", "rect", box, 0, 0, -1, name))
        elif tag == "h4" and "name" in classes and self._map is not None and self._map.cards:
            self._naming = True

    def handle_data(self, data: str) -> None:
        if self._naming and self._map is not None:
            self._map.cards[-1].title += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "h4":
            self._naming = False
        if tag != "svg" or not self._depth:
            return
        self._depth -= 1
        if not self._depth and self._wanted:
            end = self._text.index(">", self._offset()) + 1
            found = _Embedded(self._text[self._start : end])
            self.found.append(found)
            if self._is_map:
                self._map = found


_ENTITY = re.compile(r"&(?!(?:amp|lt|gt|quot|apos);)[A-Za-z]\w*;")


def read_diagrams(text: str, source: str) -> list[Diagram]:
    """The diagrams in ``text``. Raises ``ValueError`` if it has none or one that is invalid."""
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError:  # HTML, as a rule
        pass
    else:
        if _tag(root) == "svg":
            default = "diagram" if source == "<memory>" else Path(source).stem
            return [_read(root, _name(root, default))]
    diagrams = []
    try:
        for number, embedded in enumerate(_Page(text).found, 1):
            # XML does not know the names that HTML has for characters, nor its prefixes.
            markup = _ENTITY.sub(lambda match: html.unescape(match[0]), embedded.markup)
            wrapped = f'<page xmlns:xlink="http://www.w3.org/1999/xlink">{markup}</page>'
            root = ElementTree.fromstring(wrapped)[0]
            diagram = _read(root, _name(root, f"diagram {number}"))
            diagram.shapes += embedded.cards
            diagrams.append(diagram)
    except (ElementTree.ParseError, ValueError) as error:
        raise ValueError(f"cannot read the diagrams in {source}: {error}") from error
    if not diagrams:
        raise ValueError(f"there is no diagram <svg> in {source}")
    return diagrams


def _name(root: ElementTree.Element, default: str) -> str:
    if "lines" in root.get("class", "").split():
        return "Code Map"
    name = clean_text(root.get("aria-label", ""))
    return {"Flowchart": "Flow"}.get(name, name) or default


def _tag(element: ElementTree.Element) -> str:
    # A comment has a function as its tag.
    return element.tag.rpartition("}")[2] if isinstance(element.tag, str) else ""


def _declarations(style: str) -> dict[str, str]:
    pairs = (part.partition(":") for part in style.split(";"))
    return {name.strip().lower(): value.strip() for name, _, value in pairs}


# -- Drawing ---------------------------------------------------------------

_SKIPPED = frozenset("defs symbol marker clipPath mask pattern style script title desc svg".split())
# The words in a class, such as "zone" in "a-zone", that tell what a shape is.
_ROLES = (
    ("pill", {"pill"}),
    ("badge", {"badge", "icon", "dot", "dots"}),
    ("frame", {"zone", "frame", "group", "cluster", "background", "bg", "grid"}),
    ("node", {"box", "node"}),
)
_HEAD_WORDS = {"head", "arrow", "arrowhead"}
# Size, whether it is the mono font, and letter spacing in em of the texts that Atlas draws.
_FONTS = {
    "d-title": (15.0, False, 0.0),
    "d-sub": (12.0, False, 0.0),
    "d-mono": (11.0, True, 0.0),
    "a-zone-label": (11.0, True, 0.08),
    "line": (13.0, False, 0.0),
    "n-label": (12.0, False, 0.0),
    "n-text": (12.0, False, 0.0),
    "n-title": (16.0, False, 0.0),
}
# What Atlas draws on a node: where an arrow starts, its path, and that it opens a chart.
_MARKS = {"d-origin", "d-strip", "d-outline"}


@dataclass(frozen=True)
class _Context:
    """What an element has from those around it."""

    matrix: Matrix
    group: int = 0
    group_role: str = ""
    name: str = ""
    size: float = 16.0  # that of a browser
    mono: bool = False
    spacing: float = 0.0
    anchor: str = "start"


def _words(element: ElementTree.Element) -> set[str]:
    return set(re.split(r"[\s_-]+", element.get("class", "").lower()))


def _role(words: set[str]) -> str:
    return next((role for role, known in _ROLES if known & words), "")


def _entered(element: ElementTree.Element, context: _Context) -> _Context | None:
    """The context inside ``element``, or None if it is not shown."""
    style = {**element.attrib}
    for name in element.get("class", "").split():
        if name in _FONTS:
            size, mono, spacing = _FONTS[name]
            style |= {"font-size": str(size), "font-family": "monospace" if mono else "sans-serif"}
            context = replace(context, spacing=spacing)
    style |= _declarations(element.get("style", ""))
    if style.get("display") == "none" or style.get("visibility") == "hidden":
        return None
    family = style.get("font-family")
    return replace(
        context,
        matrix=multiply(context.matrix, transform(element.get("transform", ""))),
        size=length(style.get("font-size"), context.size, context.size),
        mono=context.mono if family is None else "mono" in family.lower(),
        anchor=style.get("text-anchor", context.anchor),
    )


def _view(root: ElementTree.Element) -> Box:
    values = numbers(root.get("viewBox", ""))
    if not root.get("viewBox"):
        values = [0, 0, length(root.get("width")), length(root.get("height"))]
    if len(values) != 4 or values[2] <= 0 or values[3] <= 0:
        raise ValueError("an <svg> has no valid viewBox")
    left, top, width, height = values
    return Box(left, top, left + width, top + height)


def _read(root: ElementTree.Element, name: str) -> Diagram:
    diagram = Diagram(name, _view(root))
    start = _entered(root, _Context((1, 0, 0, 1, 0, 0)))
    if start is None:
        return diagram
    waiting = [(child, start) for child in reversed(root)]
    order = groups = 0
    while waiting:
        element, outer = waiting.pop()
        tag = _tag(element)
        if tag in _SKIPPED:
            continue
        context = _entered(element, outer)
        if context is None:
            continue
        order += 1
        if tag in ("g", "a"):
            groups += 1
            title = next((child for child in element if _tag(child) == "title"), None)
            named = element.get("id") or ("" if title is None else _content(title))
            role = _role(_words(element))
            context = replace(
                context, group=groups, name=clean_text(named) or context.name, group_role=role
            )
            waiting += [(child, context) for child in reversed(element)]
        elif tag == "text":
            diagram.labels += _labels(element, context, diagram.view, order)
        elif tag in ("rect", "polygon", "ellipse", "circle"):
            if _MARKS.isdisjoint(element.get("class", "").split()):
                _add_shape(diagram, element, tag, context, order)
        elif tag in ("path", "polyline", "line"):
            _add_line(diagram, element, tag, context)
    _set_roles(diagram)
    return diagram


def _content(element: ElementTree.Element) -> str:
    return clean_text("".join(element.itertext()))


def _pairs(element: ElementTree.Element) -> list[Point]:
    values = numbers(element.get("points", ""))
    return list(zip(values[::2], values[1::2], strict=False))


def _add_shape(
    diagram: Diagram, element: ElementTree.Element, tag: str, context: _Context, order: int
) -> None:
    view = diagram.view

    def across(key: str) -> float:
        return length(element.get(key), view.width)

    def down(key: str) -> float:
        return length(element.get(key), view.height)

    words = _words(element)
    outline, radius = "rect", 0.0
    if tag == "polygon":
        points = _pairs(element)
        if len(points) == 3 or words & _HEAD_WORDS:
            diagram.heads.append((context.group, [apply(context.matrix, p) for p in points]))
            return
        outline = "diamond" if len(points) == 4 else "rect"
        if outline == "diamond" and len({x for x, _ in points}) == 2:  # an upright rectangle
            outline = "rect"
    elif tag == "rect":
        x, y, width, height = across("x"), down("y"), across("width"), down("height")
        points = [(x, y), (x + width, y), (x + width, y + height), (x, y + height)]
        given = across("rx") if element.get("rx") else down("ry")
        radius = max(0.0, min(given, width / 2, height / 2)) * math.hypot(*context.matrix[:2])
    else:
        x, y = across("cx"), down("cy")
        rx, ry = (across("r"),) * 2 if tag == "circle" else (across("rx"), down("ry"))
        points = [(x - rx, y - ry), (x + rx, y - ry), (x + rx, y + ry), (x - rx, y + ry)]
        outline = "ellipse"
    if not points:
        return
    box = bounds(apply(context.matrix, point) for point in points)
    if box.width <= 0 or box.height <= 0:
        return
    role = _role(words)
    fill = _declarations(element.get("style", "")).get("fill", element.get("fill", ""))
    if role != "node" and (
        fill.startswith("url(")
        or (box.width >= 0.98 * view.width and box.height >= 0.98 * view.height)
    ):
        role = "frame"  # the background
    elif not role and context.group_role in ("frame", "pill"):
        role = context.group_role
    name = clean_text(element.get("id", "")) or context.name
    diagram.shapes.append(Shape(role, outline, box, radius, context.group, order, name))


def _add_line(diagram: Diagram, element: ElementTree.Element, tag: str, context: _Context) -> None:
    if tag == "path":
        parts = path_lines(element.get("d", ""))
    elif tag == "polyline":
        parts = [_pairs(element)]
    else:
        ends = [length(element.get(key)) for key in ("x1", "y1", "x2", "y2")]
        parts = [[(ends[0], ends[1]), (ends[2], ends[3])]]
    words = _words(element)
    for part in parts:
        points = [apply(context.matrix, point) for point in part]
        if len(points) < 2:
            continue
        if words & _HEAD_WORDS or (len(points) > 2 and points[0] == points[-1]):
            diagram.heads.append((context.group, points))
        elif _role(words) not in ("badge", "frame"):
            name = clean_text(element.get("id", "")) or context.name
            name = name or f"edge {len(diagram.lines) + 1}"
            diagram.lines.append(Line(points, context.group, name))


def _labels(
    element: ElementTree.Element, context: _Context, view: Box, order: int
) -> Iterator[Label]:
    """Each line of a text; a ``<tspan>`` with a place of its own is one."""
    is_title = bool({"title", "name"} & _words(element))
    x = length(element.get("x"), view.width) + length(element.get("dx"))
    y = length(element.get("y"), view.height) + _shift(element, context.size)
    rows: list[tuple[str, float, float, _Context]] = [(element.text or "", x, y, context)]
    for child in element:
        inner = _entered(child, context) if _tag(child) == "tspan" else None
        if inner is not None:
            text = "".join(child.itertext())
            if {"x", "y", "dy"} & child.attrib.keys():
                x = length(child.get("x"), view.width, x)
                y = length(child.get("y"), view.height, y) + _shift(child, inner.size)
                rows.append((text, x, y, inner))
            else:
                rows[-1] = (rows[-1][0] + text, *rows[-1][1:])
        rows[-1] = (rows[-1][0] + (child.tail or ""), *rows[-1][1:])
    for raw, x, y, font in rows:
        text = clean_text(raw)
        if not text:
            continue
        size = font.size
        width = mono_width(text) * size / 12 if font.mono else text_width(text, size)
        width += font.spacing * size * len(text)
        left = x - {"middle": width / 2, "end": width}.get(font.anchor, 0.0)
        corners = [
            (left, y - 0.8 * size),
            (left + width, y - 0.8 * size),
            (left + width, y + 0.2 * size),
            (left, y + 0.2 * size),
        ]
        box = bounds(apply(font.matrix, corner) for corner in corners)
        anchor = apply(font.matrix, (x, y - 0.3 * size))
        yield Label(text, box, anchor, is_title, order)


def _shift(element: ElementTree.Element, size: float) -> float:
    value = (element.get("dy") or "").strip()
    return length(value) * (size if value.endswith("em") else 1)


def _set_roles(diagram: Diagram) -> None:
    """Decide what the shapes without a telling class are, and give each one a name."""
    drawn = {line.group for line in diagram.lines if line.group}
    unknown = [shape for shape in diagram.shapes if not shape.role]
    for shape in unknown:
        box = shape.box
        if shape.group in drawn and box.height <= _LABEL_HEIGHT:
            shape.role = "pill"
        elif min(box.width, box.height) < _SMALL or any(
            other.group == shape.group != 0
            and other.order < shape.order
            and other.role in ("", "node")
            and other.box != box
            and other.box.contains(box)
            for other in diagram.shapes
        ):
            shape.role = "badge"
    for shape in unknown:
        if not shape.role:
            around = any(
                other.role in ("", "node") and other.box != shape.box
                # What is in the same group belongs to the shape itself.
                and not other.group == shape.group != 0 and shape.box.contains(other.box)
                for other in diagram.shapes
            )
            shape.role = "frame" if around else "node"
    # The icons in a node are not lines between nodes.
    diagram.lines = [
        line
        for line in diagram.lines
        if not any(
            node.group == line.group != 0 and node.box.contains(bounds(line.points))
            for node in diagram.of("node")
        )
    ]
    texts: dict[int, str] = {}
    for label in diagram.labels:
        shape_around = container_of(diagram, label)
        if shape_around is not None:
            texts.setdefault(shape_around.order, label.text)
    for number, shape in enumerate(diagram.shapes, 1):
        shown = texts.get(shape.order, "")
        # The group of a pill has the name of the line, which says more than its text.
        shape.name = shape.name or shown or f"{shape.role} {number}"


def container_of(diagram: Diagram, label: Label) -> Shape | None:
    """The shape that a text was written on: the last one before it at that place."""
    return next(
        (
            shape
            for shape in reversed(diagram.shapes)
            if 0 <= shape.order < label.order
            and shape.box.distance(label.anchor) == 0
            and shape.box.width < diagram.view.width
        ),
        None,
    )
