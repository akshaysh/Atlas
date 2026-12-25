"""What the architecture diagram and the flowchart are drawn with, as SVG in HTML.

Every text is escaped here where it is written into the markup.

If a blueprint names paths, the class of an arrow says which one it belongs to. How a path
looks is only decided here, in ``PATH_CSS``, by its place in the list of the blueprint.
"""

from __future__ import annotations

import html
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass

from atlas.blueprint.spec import (
    ArchitectureDiagram,
    FlowchartDiagram,
    FlowPath,
    paths_from_blueprint,
)
from atlas.common.text import clean_text, escape_text, mono_width, shorten, text_width

Point = tuple[float, float]

_HEAD = (8, 4)  # length, and half of the width
_PATH_HEAD = (10, 5)  # that of a path, whose color shows better on a larger one
# The look of every diagram: thin arrows, and the same border on all boxes.
_ARROW_WIDTH = 1.5
BOX_BORDER = 1.25
_ORIGIN_RADIUS = 3.5
_PILL_HEIGHT = 16
MIN_WIDTH = 1200  # so that a small diagram is not blown up
BYPASS_MARK = " *"  # after the title of a node that can be bypassed

_BASE_CSS = (
    """
.canvas-card { background: var(--paper); color: var(--ink); border: 1px solid var(--rule);
  font: 13px/20px var(--font-body); }
.canvas-card .diagram-svg { display: block; width: 100%; height: auto; }
.canvas-card text { font-family: var(--font-body); fill: var(--ink); }
.canvas-card .d-title { font-size: 15px; font-weight: 600; }
.canvas-card .d-sub { font-size: 12px; fill: var(--muted); }
.canvas-card .d-mono { font: 11px var(--font-mono); fill: var(--muted); }
.canvas-card .d-box { fill: var(--surface); stroke: var(--rule-solid); }
.canvas-card .d-focal .d-box { fill: var(--focus); stroke: var(--focus-edge); }
.canvas-card .d-focal text { fill: var(--ink); }
.canvas-card .d-pill { fill: var(--paper); stroke: var(--rule-solid); stroke-width: 1; }
.canvas-card .d-line { fill: none; stroke: var(--structure); }
.canvas-card .d-head { fill: var(--structure); }
.canvas-card .d-strong .d-line { stroke-width: 2.25; }
.canvas-card .d-dashed .d-line { stroke-dasharray: 5 4; }
.canvas-card .d-change .d-line { stroke: var(--change); }
.canvas-card .d-change .d-head { fill: var(--change); }
.canvas-card .d-danger .d-line { stroke: var(--danger); }
.canvas-card .d-danger .d-head { fill: var(--danger); }
.canvas-card [data-area] { cursor: pointer; }
.canvas-card [data-area]:hover .d-box { stroke: var(--accent); }
.canvas-card [data-area]:focus { outline: none; }
.canvas-card [data-area]:focus-visible .d-box { stroke: var(--accent); stroke-width: 3; }
.canvas-card .legend-bar { display: flex; flex-wrap: wrap; gap: 4px 20px;
  padding: 10px 24px; border-top: 1px solid var(--rule); white-space: nowrap;
  color: var(--muted); font-size: 12px; }
.canvas-card .legend-bar b { font: 600 11px/20px var(--font-mono); letter-spacing: 0.08em;
  text-transform: uppercase; color: var(--ink); }
.canvas-card .legend-bar span { display: inline-flex; align-items: center; gap: 6px; }
.canvas-card .legend-bar svg { flex: none; }
"""
    + f"""
.canvas-card .d-line {{ stroke-width: {_ARROW_WIDTH}; }}
.canvas-card .d-box {{ stroke-width: {BOX_BORDER}; }}
"""
)

DANGER = "d-danger"
_NO_PATH = "d-no-path"  # an arrow without a path where it needs one, which is not valid
# The dashes of the line of each path. No two are alike, also without color. All arrows have
# the same thin line, that of .d-line, so that none looks more important than it is.
_PATH_LINES = (
    "",
    " stroke-dasharray: 8 5;",
    " stroke-dasharray: 0.1 4.5; stroke-linecap: round;",
    " stroke-dasharray: 11 4 2 4;",
)
PATH_CSS = f"""
.canvas-card .d-open-head {{ fill: none; stroke: var(--structure);
  stroke-width: {_ARROW_WIDTH}; }}
.canvas-card .d-origin {{ fill: var(--structure); }}
.canvas-card .d-origin.d-danger {{ fill: var(--danger); }}
""" + "".join(
    f""".canvas-card .d-path-{number} .d-line {{ stroke: var(--path-{number});{line} }}
.canvas-card .d-path-{number} .d-head {{ fill: var(--path-{number}); }}
.canvas-card .d-path-{number} .d-open-head {{ stroke: var(--path-{number}); }}
.canvas-card .d-origin.d-path-{number}, .canvas-card .d-strip.d-path-{number} {{
  fill: var(--path-{number}); }}
""" for number, line in enumerate(_PATH_LINES, 1)
)


def num(value: float) -> str:
    return f"{value:.1f}".removesuffix(".0")


def fit_text(text: str, width: float, size: float, mark: str = "") -> str:
    """``text`` as escaped markup, shortened to ``width`` in the body font.

    ``mark`` comes after it and is never cut off.
    """
    room = width - text_width(mark, size)
    return html.escape(shorten(clean_text(text), lambda t: text_width(t, size) <= room, 1) + mark)


def fit_mono(text: str, width: float) -> str:
    """``text`` for the 11px mono font, shortened to ``width`` but not yet escaped."""
    return shorten(clean_text(text), lambda t: mono_width(t) * 11 / 12 <= width, 1)


def pill_width(text: str) -> int:
    """The width of the pill of a label that is already shortened; 0 without a label."""
    return int(mono_width(text) * 11 / 12) + 14 if text else 0


def draw_pill(text: str, x: float, y: float) -> str:
    """A label with its center at ``x`` and ``y``."""
    if not text:
        return ""
    width = pill_width(text)
    return (
        f'<rect class="d-pill" x="{num(x - width / 2)}" y="{num(y - _PILL_HEIGHT / 2)}" '
        f'width="{width}" height="{_PILL_HEIGHT}" rx="{_PILL_HEIGHT // 2}"/>'
        f'<text class="d-mono" x="{num(x)}" y="{num(y + 4)}" text-anchor="middle">'
        f"{html.escape(text)}</text>"
    )


def draw_arrow(
    points: Sequence[Point], size: tuple[float, float] = _HEAD, *, is_open: bool = False
) -> str:
    """A line of level and upright parts through ``points``, with its arrowhead.

    ``size`` is the length of the head and half of its width. An open one is only its outline.
    """
    head_length, head_half = size
    corners: list[Point] = []
    for point in points:
        if corners and point == corners[-1]:
            continue
        if len(corners) > 1 and any(
            corners[-2][axis] == corners[-1][axis] == point[axis] for axis in (0, 1)
        ):
            corners.pop()
        corners.append(point)
    (before_x, before_y), (x, y) = corners[-2:]
    dx = (x > before_x) - (x < before_x)
    dy = (y > before_y) - (y < before_y)
    back = (x - dx * head_length, y - dy * head_length)
    head = (
        (x, y),
        (back[0] - dy * head_half, back[1] - dx * head_half),
        (back[0] + dy * head_half, back[1] + dx * head_half),
    )
    if is_open:
        # Its stem is a part of the head, as the end of a dashed line may be a gap.
        head = (head[1], head[0], head[2])
        stem = f"M{num(back[0])} {num(back[1])}L{num(x)} {num(y)}"
    # The line stops where the arrowhead begins, or it would show beside the tip.
    path, tip = (
        "L".join(f"{num(a)} {num(b)}" for a, b in part) for part in ((*corners[:-1], back), head)
    )
    drawn = f'<path class="d-line" d="M{path}"/>'
    if is_open:
        return f'{drawn}<path class="d-open-head" d="M{tip}{stem}"/>'
    return f'{drawn}<path class="d-head" d="M{tip}z"/>'


# -- Paths -----------------------------------------------------------------


def paths_of(
    diagram: ArchitectureDiagram | FlowchartDiagram, arch_spec: dict | None
) -> tuple[FlowPath, ...]:
    """The paths that the arrows of ``diagram`` belong to: none without a blueprint for it."""
    if arch_spec is None or diagram.source != "blueprint":
        return ()
    return paths_from_blueprint(arch_spec)


def path_style(path: str, paths: Sequence[FlowPath], *, is_danger: bool = False) -> str:
    """The class of an arrow with the id ``path``, or of what belongs to that path."""
    if is_danger:
        return DANGER
    return next(
        (f"d-path-{number}" for number, known in enumerate(paths, 1) if known.id == path), _NO_PATH
    )


def path_name(path: str, paths: Sequence[FlowPath]) -> str:
    return next((known.name for known in paths if known.id == path), "")


def draw_path_arrow(points: Sequence[Point], *, is_open: bool = False) -> str:
    return draw_arrow(points, _PATH_HEAD, is_open=is_open)


def draw_origin(point: Point, style: str, attributes: str = "") -> str:
    """The dot where an arrow of the class ``style`` leaves its box."""
    return (
        f'<circle class="d-origin {style}"{attributes} cx="{num(point[0])}" '
        f'cy="{num(point[1])}" r="{_ORIGIN_RADIUS}"/>'
    )


def path_swatches(
    styles: Collection[str],
    paths: Sequence[FlowPath],
    danger: str = "Failure or stop",
    *,
    has_open_head: bool = False,
) -> list[Swatch]:
    """The legend of the arrows with these classes, in the order of ``paths``.

    ``danger`` is what an arrow without a path stands for that has the color of danger.
    """
    names = [(f"d-path-{number}", path.name) for number, path in enumerate(paths, 1)]
    names += [(DANGER, danger), (_NO_PATH, "Without a path")]
    points = [(_ORIGIN_RADIUS, 6), (52, 6)]
    swatches = [
        Swatch(style, 52, 12, draw_path_arrow(points) + draw_origin(points[0], style), name)
        for style, name in names
        if style in styles
    ]
    if has_open_head:
        shape = draw_path_arrow([(0, 6), (28, 6)], is_open=True)
        swatches.append(Swatch("d-async", 28, 12, shape, "Asynchronous"))
    return swatches


# -- Panels ----------------------------------------------------------------


def node_ends(source: int, target: int) -> str:
    """The attributes of an arrow that tell the script of the report which nodes it touches."""
    return f' data-from="{source}" data-to="{target}"'


def open_node(style: str, name: str, area: str, number: int | None = None) -> str:
    """The start of a node's group, which is a button if it leads to an area.

    ``number`` is that of the node in ``node_ends``, for the report.
    """
    touched = "" if number is None else f' data-node="{number}"'
    click = (
        f' data-area="{html.escape(area)}" tabindex="0" role="button" '
        f'aria-label="{escape_text(name)}"'
        if area.strip()
        else ""
    )
    return f'<g class="{style}"{touched}{click}><title>{escape_text(name)}</title>'


@dataclass(frozen=True)
class Swatch:
    """A kind of box or arrow in the legend: a small picture of it and its name."""

    style: str
    width: int
    height: int
    shape: str  # markup
    text: str

    def to_html(self) -> str:
        return (
            f'<span><svg class="{self.style}" width="{self.width}" height="{self.height}" '
            f'aria-hidden="true">{self.shape}</svg>{html.escape(self.text)}</span>'
        )


def line_swatch(style: str, text: str) -> Swatch:
    return Swatch(style, 28, 12, draw_arrow([(0, 6), (28, 6)]), text)


def shape_swatch(style: str, shape: str, text: str) -> Swatch:
    return Swatch(style, 24, 14, shape, text)


def diagram_panel(
    css: str,
    name: str,
    width: float,
    height: float,
    parts: Iterable[str],
    legend: str,
    swatches: Iterable[Swatch],
) -> str:
    """The card around a drawing of ``width`` and ``height``, which is centered in it."""
    view = max(width, MIN_WIDTH)
    left = -(view - width) / 2
    return "\n".join(
        [
            '<div class="canvas-card">',
            f"<style>{_BASE_CSS}{css}</style>",
            f'<svg class="diagram-svg" viewBox="{num(left)} 0 {num(view)} {num(height)}" '
            f'role="group" aria-label="{html.escape(name)}">',
            *(part for part in parts if part),
            "</svg>",
            f'<div class="legend-bar"><b>{html.escape(legend)}</b>'
            f"{''.join(swatch.to_html() for swatch in swatches)}</div>",
            "</div>",
        ]
    )
