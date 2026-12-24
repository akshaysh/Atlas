"""Check the geometry of rendered diagrams: a report.html or a standalone SVG file.

``check_layout`` reads the drawing itself and not the blueprint behind it, so it finds what a
reader would see: boxes on top of each other, lines through boxes, and texts that do not fit.
Nothing is rendered. The widths of texts are the estimates that the diagrams are laid out
with, see ``common.text``.

What a shape stands for follows from its class, as Atlas writes it (``d-box``, ``d-pill``,
``a-zone``), and else from where it is: a box around other boxes is a frame, and a small one
beside a line is its label. The content of ``<defs>`` and of a nested ``<svg>`` is not
checked, and arcs count as straight lines.
"""

from __future__ import annotations

import html
import math
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from html.parser import HTMLParser
from itertools import combinations, pairwise
from pathlib import Path
from typing import Literal
from xml.etree import ElementTree

from repo_atlas.common.text import clean_text, mono_width, text_width

Severity = Literal["error", "warning"]
Point = tuple[float, float]
Matrix = tuple[float, float, float, float, float, float]

_TOLERANCE = 1.0
_TOUCH = 4.0  # how far the end of a line may be from the node that it belongs to
_PADDING = 4.0  # between a text and the outline around it
_HEAD_REACH = 24.0  # from the end of a line to the tip of its arrowhead, at most
_LABEL_HEIGHT = 28.0  # of an unclassified box beside a line, at most
_SMALL = 20.0  # an unclassified shape below this size is no node
_CURVE_STEPS = 16


@dataclass(frozen=True)
class LayoutIssue:
    diagram: str
    rule: str
    severity: Severity
    element_id: str
    message: str
    suggested_fix: str

    def to_dict(self) -> dict[str, str]:
        """Return a fresh, JSON-serializable dict."""
        return {
            "diagram": self.diagram,
            "rule": self.rule,
            "severity": self.severity,
            "element_id": self.element_id,
            "message": self.message,
            "suggested_fix": self.suggested_fix,
        }


@dataclass(frozen=True)
class LayoutReport:
    source: str
    diagrams_checked: int
    issues: tuple[LayoutIssue, ...]

    @property
    def valid(self) -> bool:
        """Whether there are no errors; there may be warnings."""
        return all(issue.severity != "error" for issue in self.issues)

    @property
    def strict_valid(self) -> bool:
        """Whether there are no issues at all."""
        return not self.issues

    def to_dict(self) -> dict[str, object]:
        """Return a fresh, JSON-serializable dict (tuples become lists)."""
        return {
            "source": self.source,
            "diagrams_checked": self.diagrams_checked,
            "valid": self.valid,
            "strict_valid": self.strict_valid,
            "issues": [issue.to_dict() for issue in self.issues],
        }


def check_layout(path_or_text: Path | str, *, source: str = "<memory>") -> LayoutReport:
    """Check every diagram in an HTML page or an SVG file.

    A string with a ``<`` in it is the markup itself; any other string is a path. ``source``
    names the markup in the report, and a file has its path there by default. Raises
    ``OSError`` if the file cannot be read, and ``ValueError`` if it has no diagram or one
    that is not well-formed.
    """
    if isinstance(path_or_text, str) and "<" in path_or_text:
        text = path_or_text
    else:
        if not str(path_or_text):
            raise ValueError("the path of the artifact must not be empty")
        text = Path(path_or_text).read_text(encoding="utf-8-sig")
        if source == "<memory>":
            source = str(path_or_text)
    diagrams = _diagrams(text, source)
    issues = [issue for diagram in diagrams for issue in _check(diagram)]
    return LayoutReport(source, len(diagrams), tuple(issues))


# -- Geometry --------------------------------------------------------------


@dataclass(frozen=True)
class _Box:
    left: float
    top: float
    right: float
    bottom: float

    @property
    def width(self) -> float:
        return self.right - self.left

    @property
    def height(self) -> float:
        return self.bottom - self.top

    def overlap(self, other: _Box) -> tuple[float, float]:
        """How far the boxes overlap in x and in y; negative for a gap."""
        return (
            min(self.right, other.right) - max(self.left, other.left),
            min(self.bottom, other.bottom) - max(self.top, other.top),
        )

    def contains(self, other: _Box) -> bool:
        return (
            self.left <= other.left
            and self.top <= other.top
            and self.right >= other.right
            and self.bottom >= other.bottom
        )

    def distance(self, point: Point) -> float:
        """How far ``point`` is outside the box; 0 if it is inside."""
        x, y = point
        return math.hypot(
            max(self.left - x, 0, x - self.right), max(self.top - y, 0, y - self.bottom)
        )

    def crossed_by(self, start: Point, end: Point) -> bool:
        """Whether a line passes through the inside, by more than the tolerance."""
        low, high = 0.0, 1.0
        for a, b, near, far in (
            (start[0], end[0], self.left + _TOLERANCE, self.right - _TOLERANCE),
            (start[1], end[1], self.top + _TOLERANCE, self.bottom - _TOLERANCE),
        ):
            if a == b:
                if not near < a < far:
                    return False
                continue
            first, second = sorted(((near - a) / (b - a), (far - a) / (b - a)))
            low, high = max(low, first), min(high, second)
        return low < high


def _bounds(points: Iterable[Point]) -> _Box:
    xs, ys = zip(*points, strict=True)
    return _Box(min(xs), min(ys), max(xs), max(ys))


def _apply(matrix: Matrix, point: Point) -> Point:
    a, b, c, d, e, f = matrix
    x, y = point
    return a * x + c * y + e, b * x + d * y + f


def _multiply(outer: Matrix, inner: Matrix) -> Matrix:
    a, b, c, d, _, _ = outer
    e, f = _apply(outer, (inner[4], inner[5]))
    return (
        a * inner[0] + c * inner[1],
        b * inner[0] + d * inner[1],
        a * inner[2] + c * inner[3],
        b * inner[2] + d * inner[3],
        e,
        f,
    )


_NUMBER = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_TRANSFORM = re.compile(r"(\w+)\s*\(([^()]*)\)")


def _numbers(text: str) -> list[float]:
    return [number for match in _NUMBER.findall(text) if math.isfinite(number := float(match))]


def _length(value: str | None, full: float = 0.0, default: float = 0.0) -> float:
    """The first number of ``value``, where 100% stands for ``full``."""
    numbers = _numbers(value or "")
    if not numbers:
        return default
    return numbers[0] * full / 100 if (value or "").strip().endswith("%") else numbers[0]


def _transform(text: str) -> Matrix:
    result: Matrix = (1, 0, 0, 1, 0, 0)
    for name, arguments in _TRANSFORM.findall(text):
        n = _numbers(arguments)
        step: Matrix
        if name == "matrix" and len(n) == 6:
            step = (n[0], n[1], n[2], n[3], n[4], n[5])
        elif name == "translate" and n:
            step = (1, 0, 0, 1, n[0], n[1] if len(n) > 1 else 0)
        elif name == "scale" and n:
            step = (n[0], 0, 0, n[1] if len(n) > 1 else n[0], 0, 0)
        elif name == "rotate" and n:
            cos, sin = math.cos(math.radians(n[0])), math.sin(math.radians(n[0]))
            x, y = (n[1], n[2]) if len(n) == 3 else (0.0, 0.0)
            step = (cos, sin, -sin, cos, x - cos * x + sin * y, y - sin * x - cos * y)
        elif name == "skewX" and n:
            step = (1, 0, math.tan(math.radians(n[0])), 1, 0, 0)
        elif name == "skewY" and n:
            step = (1, math.tan(math.radians(n[0])), 0, 1, 0, 0)
        else:
            continue
        result = _multiply(result, step)
    return result


_COMMAND = re.compile(r"[\s,]*([MmLlHhVvZzCcSsQqTtAa])")
_ARGUMENT = re.compile(rf"[\s,]*({_NUMBER.pattern})")
_FLAG = re.compile(r"[\s,]*([01])")
_ARGUMENTS = {"M": 2, "L": 2, "H": 1, "V": 1, "Z": 0, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7}


def _path_commands(data: str) -> Iterator[tuple[str, list[float]]]:
    """Each command with its arguments, up to the first mistake, as a browser draws it."""
    position, command = 0, ""
    while True:
        if match := _COMMAND.match(data, position):
            command, position = match[1], match.end()
        elif command in ("", "Z", "z"):
            return
        arguments: list[float] = []
        for index in range(_ARGUMENTS[command.upper()]):
            # The two flags of an arc may be written without a space after them.
            pattern = _FLAG if command in "Aa" and index in (3, 4) else _ARGUMENT
            match = pattern.match(data, position)
            if match is None or not math.isfinite(float(match[1])):
                return
            arguments.append(float(match[1]))
            position = match.end()
        yield command, arguments
        # More points after a move are lines.
        command = {"M": "L", "m": "l"}.get(command, command)


def _path_lines(data: str) -> list[list[Point]]:
    """The points of each part of a path, with curves as short straight lines."""
    parts: list[list[Point]] = []
    here: Point = (0.0, 0.0)
    control: Point | None = None  # of the curve before, which S and T continue
    before = ""
    for command, n in _path_commands(data):
        kind = command.upper()
        origin = here if command.islower() else (0.0, 0.0)
        if kind == "Z":
            if parts:
                here = parts[-1][0]
                parts[-1].append(here)
            before = kind
            continue
        if kind == "H":
            points = [(n[0] + origin[0], here[1])]
        elif kind == "V":
            points = [(here[0], n[0] + origin[1])]
        else:
            pairs = n[5:] if kind == "A" else n
            points = [
                (x + origin[0], y + origin[1]) for x, y in zip(pairs[::2], pairs[1::2], strict=True)
            ]
        if kind == "M":
            parts.append([points[0]])
        else:
            if not parts:  # a path has to start with a move
                return []
            if before == "Z":
                parts.append([here])
            if kind in "ST":
                smooth = control is not None and before in ("CS" if kind == "S" else "QT")
                known = control if smooth and control is not None else here
                points.insert(0, (2 * here[0] - known[0], 2 * here[1] - known[1]))
            if kind in "CSQT":
                control = points[-2]
                parts[-1] += _curve([here, *points])
            else:
                parts[-1].append(points[-1])
        here = points[-1]
        before = kind
    return parts


def _curve(points: list[Point]) -> list[Point]:
    """Points on a Bézier curve, without its start."""
    result = []
    for step in range(1, _CURVE_STEPS + 1):
        t = step / _CURVE_STEPS
        level = points
        while len(level) > 1:
            level = [
                (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t) for a, b in pairwise(level)
            ]
        result.append(level[0])
    return result


# -- Documents -------------------------------------------------------------


@dataclass
class _Shape:
    role: str  # node | pill | frame | badge, or "" until _set_roles decides
    outline: str  # rect | diamond | ellipse
    box: _Box
    radius: float
    group: int  # the nearest <g>, or 0
    order: int
    name: str
    title: str = ""  # of a card of the map, whose text is not in the drawing


@dataclass
class _Label:
    text: str
    box: _Box
    anchor: Point
    is_title: bool
    order: int


@dataclass
class _Line:
    points: list[Point]
    group: int
    name: str


@dataclass
class _Diagram:
    name: str
    view: _Box
    shapes: list[_Shape] = field(default_factory=list)
    labels: list[_Label] = field(default_factory=list)
    lines: list[_Line] = field(default_factory=list)
    heads: list[tuple[int, list[Point]]] = field(default_factory=list)  # with their group

    def of(self, *roles: str) -> list[_Shape]:
        return [shape for shape in self.shapes if shape.role in roles]


@dataclass
class _Embedded:
    """An ``<svg>`` in a page, and the cards that the map has as HTML on top of it."""

    markup: str
    cards: list[_Shape] = field(default_factory=list)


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
                _length(style.get(key)) for key in ("left", "top", "width", "height")
            )
            box = _Box(left, top, left + width, top + height)
            name = clean_text(given.get("data-area", "")) or f"card {len(self._map.cards) + 1}"
            self._map.cards.append(_Shape("node", "rect", box, 0, 0, -1, name))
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


def _diagrams(text: str, source: str) -> list[_Diagram]:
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
}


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
        matrix=_multiply(context.matrix, _transform(element.get("transform", ""))),
        size=_length(style.get("font-size"), context.size, context.size),
        mono=context.mono if family is None else "mono" in family.lower(),
        anchor=style.get("text-anchor", context.anchor),
    )


def _view(root: ElementTree.Element) -> _Box:
    numbers = _numbers(root.get("viewBox", ""))
    if not root.get("viewBox"):
        numbers = [0, 0, _length(root.get("width")), _length(root.get("height"))]
    if len(numbers) != 4 or numbers[2] <= 0 or numbers[3] <= 0:
        raise ValueError("an <svg> has no valid viewBox")
    left, top, width, height = numbers
    return _Box(left, top, left + width, top + height)


def _read(root: ElementTree.Element, name: str) -> _Diagram:
    diagram = _Diagram(name, _view(root))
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
            _add_shape(diagram, element, tag, context, order)
        elif tag in ("path", "polyline", "line"):
            _add_line(diagram, element, tag, context)
    _set_roles(diagram)
    return diagram


def _content(element: ElementTree.Element) -> str:
    return clean_text("".join(element.itertext()))


def _pairs(element: ElementTree.Element) -> list[Point]:
    numbers = _numbers(element.get("points", ""))
    return list(zip(numbers[::2], numbers[1::2], strict=False))


def _add_shape(
    diagram: _Diagram, element: ElementTree.Element, tag: str, context: _Context, order: int
) -> None:
    view = diagram.view

    def across(key: str) -> float:
        return _length(element.get(key), view.width)

    def down(key: str) -> float:
        return _length(element.get(key), view.height)

    words = _words(element)
    outline, radius = "rect", 0.0
    if tag == "polygon":
        points = _pairs(element)
        if len(points) == 3 or words & _HEAD_WORDS:
            diagram.heads.append((context.group, [_apply(context.matrix, p) for p in points]))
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
    box = _bounds(_apply(context.matrix, point) for point in points)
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
    diagram.shapes.append(_Shape(role, outline, box, radius, context.group, order, name))


def _add_line(diagram: _Diagram, element: ElementTree.Element, tag: str, context: _Context) -> None:
    if tag == "path":
        parts = _path_lines(element.get("d", ""))
    elif tag == "polyline":
        parts = [_pairs(element)]
    else:
        ends = [_length(element.get(key)) for key in ("x1", "y1", "x2", "y2")]
        parts = [[(ends[0], ends[1]), (ends[2], ends[3])]]
    words = _words(element)
    for part in parts:
        points = [_apply(context.matrix, point) for point in part]
        if len(points) < 2:
            continue
        if words & _HEAD_WORDS or (len(points) > 2 and points[0] == points[-1]):
            diagram.heads.append((context.group, points))
        elif _role(words) not in ("badge", "frame"):
            name = clean_text(element.get("id", "")) or context.name
            name = name or f"edge {len(diagram.lines) + 1}"
            diagram.lines.append(_Line(points, context.group, name))


def _labels(
    element: ElementTree.Element, context: _Context, view: _Box, order: int
) -> Iterator[_Label]:
    """Each line of a text; a ``<tspan>`` with a place of its own is one."""
    is_title = bool({"title", "name"} & _words(element))
    x = _length(element.get("x"), view.width) + _length(element.get("dx"))
    y = _length(element.get("y"), view.height) + _shift(element, context.size)
    rows: list[tuple[str, float, float, _Context]] = [(element.text or "", x, y, context)]
    for child in element:
        inner = _entered(child, context) if _tag(child) == "tspan" else None
        if inner is not None:
            text = "".join(child.itertext())
            if {"x", "y", "dy"} & child.attrib.keys():
                x = _length(child.get("x"), view.width, x)
                y = _length(child.get("y"), view.height, y) + _shift(child, inner.size)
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
        box = _bounds(_apply(font.matrix, corner) for corner in corners)
        anchor = _apply(font.matrix, (x, y - 0.3 * size))
        yield _Label(text, box, anchor, is_title, order)


def _shift(element: ElementTree.Element, size: float) -> float:
    value = (element.get("dy") or "").strip()
    return _length(value) * (size if value.endswith("em") else 1)


def _set_roles(diagram: _Diagram) -> None:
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
            node.group == line.group != 0 and node.box.contains(_bounds(line.points))
            for node in diagram.of("node")
        )
    ]
    texts: dict[int, str] = {}
    for label in diagram.labels:
        shape_around = _container(diagram, label)
        if shape_around is not None:
            texts.setdefault(shape_around.order, label.text)
    for number, shape in enumerate(diagram.shapes, 1):
        shown = texts.get(shape.order, "")
        # The group of a pill has the name of the line, which says more than its text.
        shape.name = shape.name or shown or f"{shape.role} {number}"


def _container(diagram: _Diagram, label: _Label) -> _Shape | None:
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


# -- Rules -----------------------------------------------------------------


def _check(diagram: _Diagram) -> Iterator[LayoutIssue]:
    yield from _box_overlaps(diagram)
    yield from _out_of_frame(diagram)
    yield from _crossed_nodes(diagram)
    yield from _overflowing_labels(diagram)
    yield from _pill_overlaps(diagram)


def _px(value: float) -> str:
    return f"{math.ceil(value * 10) / 10:g} px"


def _overlapping(first: _Shape, second: _Shape) -> tuple[float, float] | None:
    across, down = first.box.overlap(second.box)
    return (across, down) if min(across, down) > _TOLERANCE else None


def _way_out(fixed: _Box, moved: _Box) -> str:
    """The shortest move that takes ``moved`` off ``fixed``."""
    moves = {
        "right": fixed.right - moved.left,
        "left": moved.right - fixed.left,
        "down": fixed.bottom - moved.top,
        "up": moved.bottom - fixed.top,
    }
    way = min(moves, key=lambda key: moves[key])
    return f"{_px(moves[way])} {way}"


def _box_overlaps(diagram: _Diagram) -> Iterator[LayoutIssue]:
    for first, second in combinations(diagram.of("node"), 2):
        if found := _overlapping(first, second):
            yield LayoutIssue(
                diagram.name,
                "box-overlap",
                "error",
                second.name,
                f"node {second.name!r} overlaps node {first.name!r} "
                f"by {_px(found[0])} x {_px(found[1])}",
                f"move {second.name!r} at least {_way_out(first.box, second.box)}, or place the "
                "two nodes in different columns or rows",
            )


def _out_of_frame(diagram: _Diagram) -> Iterator[LayoutIssue]:
    view = diagram.view
    items = [
        *(("node", shape.name, shape.box) for shape in diagram.of("node")),
        *(("edge label", shape.name, shape.box) for shape in diagram.of("pill")),
        *(("text", label.text, label.box) for label in diagram.labels),
    ]
    for what, name, box in items:
        sides = {
            "left": view.left - box.left,
            "top": view.top - box.top,
            "right": box.right - view.right,
            "bottom": box.bottom - view.bottom,
        }
        outside = {side: by for side, by in sides.items() if by > _TOLERANCE}
        if not outside:
            continue
        left, top = min(view.left, box.left), min(view.top, box.top)
        width, height = max(view.right, box.right) - left, max(view.bottom, box.bottom) - top
        by_side = " and ".join(f"{_px(by)} at the {side}" for side, by in outside.items())
        yield LayoutIssue(
            diagram.name,
            "out-of-frame",
            "error",
            name,
            f"{what} {name!r} extends outside the viewBox by {by_side}",
            f"move {name!r} inside, or enlarge the viewBox to at least "
            f'"{math.floor(left)} {math.floor(top)} {math.ceil(width)} {math.ceil(height)}"',
        )


def _with_tip(diagram: _Diagram, line: _Line) -> list[Point]:
    """The points of a line up to the tip of its arrowhead, where Atlas's lines stop short."""
    end = line.points[-1]
    tips = [
        max(points, key=lambda point: math.dist(point, end))
        for group, points in diagram.heads
        if group == line.group and points and _bounds(points).distance(end) <= _TOUCH
    ]
    tip = min(tips, key=lambda point: math.dist(point, end), default=end)
    return [*line.points, tip] if 0 < math.dist(tip, end) <= _HEAD_REACH else line.points


def _crossed_nodes(diagram: _Diagram) -> Iterator[LayoutIssue]:
    nodes = diagram.of("node")
    for line in diagram.lines:
        points = _with_tip(diagram, line)
        for node in nodes:
            box = node.box
            if any(box.distance(end) <= _TOUCH for end in (points[0], points[-1])):
                continue  # its source or its target
            if any(box.crossed_by(a, b) for a, b in pairwise(points)):
                yield LayoutIssue(
                    diagram.name,
                    "edge-crosses-node",
                    "warning",
                    line.name,
                    f"edge {line.name!r} passes through node {node.name!r}, "
                    "which is neither its source nor its target",
                    f"route the edge around {node.name!r}, above y={box.top:g} or below "
                    f"y={box.bottom:g}, or move that node to another column or row",
                )


def _room(shape: _Shape, label: _Label) -> _Box:
    """The part of a shape that is as wide as its outline at the height of a text."""
    box = shape.box
    half = box.height / 2
    middle = box.top + half
    offset = min(half, max(abs(label.box.top - middle), abs(label.box.bottom - middle)))
    inset = 0.0
    if shape.role == "node" and shape.outline == "diamond":
        inset = offset / half * box.width / 2
    elif shape.role == "node" and shape.outline == "ellipse":
        inset = (1 - math.sqrt(1 - (offset / half) ** 2)) * box.width / 2
    elif shape.role == "node" and offset > half - shape.radius:
        inset = shape.radius - math.sqrt(shape.radius**2 - (offset - half + shape.radius) ** 2)
    return replace(box, left=box.left + inset, right=box.right - inset)


def _overflowing_labels(diagram: _Diagram) -> Iterator[LayoutIssue]:
    def issue(name: str, message: str, fix: str) -> LayoutIssue:
        return LayoutIssue(diagram.name, "label-overflow", "warning", name, message, fix)

    def truncated(name: str, title: str) -> LayoutIssue:
        return issue(
            name,
            f"the title of node {name!r} is cut off: {title!r}",
            f"shorten the title to fewer than {len(title)} characters, "
            "and move the details to its subtitle",
        )

    placed = [(label, _container(diagram, label)) for label in diagram.labels]
    # Without a class, the first text in a node is its title.
    titled = {shape.order for label, shape in placed if shape is not None and label.is_title}
    for label, shape in placed:
        if shape is None:
            continue
        room = _room(shape, label)
        inner = max(0.0, room.width - 2 * _PADDING)
        width = label.box.width
        beyond = max(room.left - label.box.left, label.box.right - room.right)
        if width > inner + _TOLERANCE or beyond > _TOLERANCE:
            keep = int(len(label.text) * min(1.0, inner / width))
            # A text that is short enough only starts too far to one side.
            shorter = (
                f"shorten it to about {keep} characters"
                if 0 < keep < len(label.text)
                else f"move it at least {_px(max(beyond, _TOLERANCE))} inwards"
            )
            yield issue(
                shape.name,
                f"text {label.text!r} needs about {_px(width)}, but its {shape.role} "
                f"has room for {_px(inner)} there",
                f"{shorter}, or make the {shape.role} at least "
                f"{_px(shape.box.width - inner + width)} wide",
            )
        is_title = label.is_title or shape.order not in titled
        if shape.role == "node":
            titled.add(shape.order)
            if is_title and label.text.endswith(("…", "...")):
                yield truncated(shape.name, label.text)
    for shape in diagram.of("node"):
        if clean_text(shape.title).endswith("…"):
            yield truncated(shape.name, clean_text(shape.title))


def _pill_overlaps(diagram: _Diagram) -> Iterator[LayoutIssue]:
    pills = diagram.of("pill")
    pairs = [(first, second, "edge label") for first, second in combinations(pills, 2)]
    pairs += [(node, pill, "node") for pill in pills for node in diagram.of("node")]
    for other, pill, what in pairs:
        if found := _overlapping(other, pill):
            yield LayoutIssue(
                diagram.name,
                "pill-overlap",
                "warning",
                pill.name,
                f"edge label {pill.name!r} overlaps {what} {other.name!r} "
                f"by {_px(found[0])} x {_px(found[1])}",
                f"move the label at least {_way_out(other.box, pill.box)}, "
                "or shorten its text so that its pill is narrower",
            )
