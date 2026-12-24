"""Boxes, transformations and paths of an SVG drawing, as plain numbers."""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from itertools import pairwise

Point = tuple[float, float]
Matrix = tuple[float, float, float, float, float, float]

TOLERANCE = 1.0  # up to which a difference does not count
_CURVE_STEPS = 16
_ON_LINE = 1e-6  # how far from a line a point is still on it


@dataclass(frozen=True)
class Box:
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

    def overlap(self, other: Box) -> tuple[float, float]:
        """How far the boxes overlap in x and in y; negative for a gap."""
        return (
            min(self.right, other.right) - max(self.left, other.left),
            min(self.bottom, other.bottom) - max(self.top, other.top),
        )

    def contains(self, other: Box) -> bool:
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
            (start[0], end[0], self.left + TOLERANCE, self.right - TOLERANCE),
            (start[1], end[1], self.top + TOLERANCE, self.bottom - TOLERANCE),
        ):
            if a == b:
                if not near < a < far:
                    return False
                continue
            first, second = sorted(((near - a) / (b - a), (far - a) / (b - a)))
            low, high = max(low, first), min(high, second)
        return low < high


def bounds(points: Iterable[Point]) -> Box:
    xs, ys = zip(*points, strict=True)
    return Box(min(xs), min(ys), max(xs), max(ys))


def apply(matrix: Matrix, point: Point) -> Point:
    a, b, c, d, e, f = matrix
    x, y = point
    return a * x + c * y + e, b * x + d * y + f


def multiply(outer: Matrix, inner: Matrix) -> Matrix:
    a, b, c, d, _, _ = outer
    e, f = apply(outer, (inner[4], inner[5]))
    return (
        a * inner[0] + c * inner[1],
        b * inner[0] + d * inner[1],
        a * inner[2] + c * inner[3],
        b * inner[2] + d * inner[3],
        e,
        f,
    )


def crossings(first: Sequence[Point], second: Sequence[Point]) -> int:
    """How often two lines of straight parts cross.

    They have to go on to the other side of each other. So lines that only touch, that run on
    top of each other or that meet at an end of one of them do not count.
    """
    first, second = _without_middles(first), _without_middles(second)
    if len(first) < 2 or len(second) < 2:
        return 0
    if min(bounds(first).overlap(bounds(second))) < 0:
        return 0
    places = [
        place
        for a, b in pairwise(first)
        for c, d in pairwise(second)
        if (place := _crossing(a, b, c, d)) is not None
    ]
    places += [*_corners_on(first, second), *_corners_on(second, first)]
    ends = (first[0], first[-1], second[0], second[-1])
    return sum(all(math.dist(place, end) > TOLERANCE for end in ends) for place in places)


def _side(point: Point, start: Point, end: Point) -> int:
    """On which side of the line through two points ``point`` is: 1, -1, or 0 for on it.

    Two equal points, as where an arrow goes back the way it came, have no sides.
    """
    dx, dy = end[0] - start[0], end[1] - start[1]
    size = math.hypot(dx, dy)
    if size == 0:
        return 0
    away = (dx * (point[1] - start[1]) - dy * (point[0] - start[0])) / size
    return 0 if abs(away) <= _ON_LINE else 1 if away > 0 else -1


def _without_middles(points: Sequence[Point]) -> list[Point]:
    """``points`` without repeated ones and those on the way straight on."""
    kept: list[Point] = []
    for point in points:
        if kept and math.dist(kept[-1], point) <= _ON_LINE:
            continue
        if len(kept) > 1 and _side(kept[-1], kept[-2], point) == 0:
            (ax, ay), (bx, by) = kept[-2:]
            if (bx - ax) * (point[0] - bx) + (by - ay) * (point[1] - by) > 0:
                kept.pop()
        kept.append(point)
    return kept


def _crossing(a: Point, b: Point, c: Point, d: Point) -> Point | None:
    """Where the inner parts of the lines from ``a`` to ``b`` and from ``c`` to ``d`` cross."""
    if (
        max(a[0], b[0]) < min(c[0], d[0])
        or max(c[0], d[0]) < min(a[0], b[0])
        or max(a[1], b[1]) < min(c[1], d[1])
        or max(c[1], d[1]) < min(a[1], b[1])
    ):
        return None
    if _side(a, c, d) * _side(b, c, d) >= 0 or _side(c, a, b) * _side(d, a, b) >= 0:
        return None
    dx, dy, ex, ey = b[0] - a[0], b[1] - a[1], d[0] - c[0], d[1] - c[1]
    part = ((c[0] - a[0]) * ey - (c[1] - a[1]) * ex) / (dx * ey - dy * ex)
    return a[0] + part * dx, a[1] + part * dy


def _corners_on(line: Sequence[Point], other: Sequence[Point]) -> Iterator[Point]:
    """The corners of ``line`` that are on ``other``, where it goes on to the other side."""
    for before, corner, after in zip(line, line[1:], line[2:], strict=False):
        for start, end in pairwise(other):
            if (
                _side(corner, start, end) == 0
                and bounds((start, end)).distance(corner) <= _ON_LINE
                and min(math.dist(corner, start), math.dist(corner, end)) > _ON_LINE
                and _side(before, start, end) * _side(after, start, end) < 0
            ):
                yield corner


_NUMBER = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_TRANSFORM = re.compile(r"\b(\w+)\s*\(([^()]*)\)")


def numbers(text: str) -> list[float]:
    return [number for match in _NUMBER.findall(text) if math.isfinite(number := float(match))]


def length(value: str | None, full: float = 0.0, default: float = 0.0) -> float:
    """The first number of ``value``, where 100% stands for ``full``."""
    found = numbers(value or "")
    if not found:
        return default
    return found[0] * full / 100 if (value or "").strip().endswith("%") else found[0]


def transform(text: str) -> Matrix:
    result: Matrix = (1, 0, 0, 1, 0, 0)
    for name, arguments in _TRANSFORM.findall(text):
        n = numbers(arguments)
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
        result = multiply(result, step)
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


def path_lines(data: str) -> list[list[Point]]:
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
