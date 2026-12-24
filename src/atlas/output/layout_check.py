"""Check the geometry of rendered diagrams: a report.html or a standalone SVG file.

``check_layout`` reads the drawing itself and not the blueprint behind it, see ``drawing``, so
it finds what a reader would see: boxes on top of each other, lines through boxes, and texts
that do not fit. Nothing is rendered. The widths of texts are the estimates that the diagrams
are laid out with, see ``common.text``.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass, replace
from itertools import combinations, pairwise
from pathlib import Path
from typing import Literal

from atlas.common.text import clean_text
from atlas.output.drawing import Diagram, Label, Line, Shape, container_of, read_diagrams
from atlas.output.geometry import TOLERANCE, Box, Point, bounds
from atlas.output.svg import BYPASS_MARK

Severity = Literal["error", "warning"]

_TOUCH = 4.0  # how far the end of a line may be from the node that it belongs to
_PADDING = 4.0  # between a text and the outline around it
_HEAD_REACH = 24.0  # from the end of a line to the tip of its arrowhead, at most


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
    try:
        diagrams = read_diagrams(text, source)
        issues = [issue for diagram in diagrams for issue in _check(diagram)]
    except OverflowError as error:
        raise ValueError(f"the coordinates in {source} are too large") from error
    return LayoutReport(source, len(diagrams), tuple(issues))


# -- Rules -----------------------------------------------------------------


def _check(diagram: Diagram) -> Iterator[LayoutIssue]:
    yield from _box_overlaps(diagram)
    yield from _out_of_frame(diagram)
    yield from _crossed_nodes(diagram)
    yield from _overflowing_labels(diagram)
    yield from _pill_overlaps(diagram)


def _px(value: float) -> str:
    return f"{math.ceil(value * 10) / 10:g} px"


def _overlapping(first: Shape, second: Shape) -> tuple[float, float] | None:
    across, down = first.box.overlap(second.box)
    return (across, down) if min(across, down) > TOLERANCE else None


def _way_out(fixed: Box, moved: Box) -> str:
    """The shortest move that takes ``moved`` off ``fixed``."""
    moves = {
        "right": fixed.right - moved.left,
        "left": moved.right - fixed.left,
        "down": fixed.bottom - moved.top,
        "up": moved.bottom - fixed.top,
    }
    way = min(moves, key=lambda key: moves[key])
    return f"{_px(moves[way])} {way}"


def _box_overlaps(diagram: Diagram) -> Iterator[LayoutIssue]:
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


def _out_of_frame(diagram: Diagram) -> Iterator[LayoutIssue]:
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
        outside = {side: by for side, by in sides.items() if by > TOLERANCE}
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


def _with_tip(diagram: Diagram, line: Line) -> list[Point]:
    """The points of a line up to the tip of its arrowhead, where Atlas's lines stop short."""
    end = line.points[-1]
    tips = [
        max(points, key=lambda point: math.dist(point, end))
        for group, points in diagram.heads
        if group == line.group and points and bounds(points).distance(end) <= _TOUCH
    ]
    tip = min(tips, key=lambda point: math.dist(point, end), default=end)
    return [*line.points, tip] if 0 < math.dist(tip, end) <= _HEAD_REACH else line.points


def _crossed_nodes(diagram: Diagram) -> Iterator[LayoutIssue]:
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


def _room(shape: Shape, label: Label) -> Box:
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


def _overflowing_labels(diagram: Diagram) -> Iterator[LayoutIssue]:
    def issue(name: str, message: str, fix: str) -> LayoutIssue:
        return LayoutIssue(diagram.name, "label-overflow", "warning", name, message, fix)

    def truncated(name: str, title: str) -> LayoutIssue:
        return issue(
            name,
            f"the title of node {name!r} is cut off: {title!r}",
            f"shorten the title to fewer than {len(title)} characters, "
            "and move the details to its subtitle",
        )

    placed = [(label, container_of(diagram, label)) for label in diagram.labels]
    # Without a class, the first text in a node is its title.
    titled = {shape.order for label, shape in placed if shape is not None and label.is_title}
    for label, shape in placed:
        if shape is None:
            continue
        room = _room(shape, label)
        inner = max(0.0, room.width - 2 * _PADDING)
        width = label.box.width
        beyond = max(room.left - label.box.left, label.box.right - room.right)
        if width > inner + TOLERANCE or beyond > TOLERANCE:
            keep = int(len(label.text) * min(1.0, inner / width))
            # A text that is short enough only starts too far to one side.
            shorter = (
                f"shorten it to about {keep} characters"
                if 0 < keep < len(label.text)
                else f"move it at least {_px(max(beyond, TOLERANCE))} inwards"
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
            if is_title and label.text.removesuffix(BYPASS_MARK).endswith(("…", "...")):
                yield truncated(shape.name, label.text)
    for shape in diagram.of("node"):
        if clean_text(shape.title).endswith("…"):
            yield truncated(shape.name, clean_text(shape.title))


def _pill_overlaps(diagram: Diagram) -> Iterator[LayoutIssue]:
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
