"""What the architecture diagram and the flowchart are drawn with, as SVG in HTML.

Every text is escaped here where it is written into the markup.
"""

from __future__ import annotations

import html
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from atlas.common.text import clean_text, escape_text, mono_width, shorten, text_width

Point = tuple[float, float]

_HEAD_LENGTH, _HEAD_HALF = 8, 4
_PILL_HEIGHT = 16
MIN_WIDTH = 1200  # so that a small diagram is not blown up
BYPASS_MARK = " *"  # after the title of a node that can be bypassed

_BASE_CSS = """
.canvas-card { background: var(--paper); color: var(--ink); border: 1px solid var(--rule);
  font: 13px/20px var(--font-body); }
.canvas-card .diagram-svg { display: block; width: 100%; height: auto; }
.canvas-card text { font-family: var(--font-body); fill: var(--ink); }
.canvas-card .d-title { font-size: 15px; font-weight: 600; }
.canvas-card .d-sub { font-size: 12px; fill: var(--muted); }
.canvas-card .d-mono { font: 11px var(--font-mono); fill: var(--muted); }
.canvas-card .d-box { fill: var(--surface); stroke: var(--rule-solid); stroke-width: 1.25; }
.canvas-card .d-focal .d-box { fill: var(--focus); stroke: var(--focus-edge);
  stroke-width: 2; }
.canvas-card .d-focal text { fill: var(--ink); }
.canvas-card .d-pill { fill: var(--paper); stroke: var(--rule-solid); stroke-width: 1; }
.canvas-card .d-line { fill: none; stroke: var(--structure); stroke-width: 1.5; }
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
.canvas-card .legend-bar { display: flex; flex-wrap: nowrap; gap: 20px; overflow-x: auto;
  padding: 10px 24px; border-top: 1px solid var(--rule); white-space: nowrap;
  color: var(--muted); font-size: 12px; }
.canvas-card .legend-bar b { font: 600 11px/20px var(--font-mono); letter-spacing: 0.08em;
  text-transform: uppercase; color: var(--ink); }
.canvas-card .legend-bar span { display: inline-flex; align-items: center; gap: 6px; }
.canvas-card .legend-bar svg { flex: none; }
"""


def num(value: float) -> str:
    return f"{value:.1f}".removesuffix(".0")


def can_be_bypassed(bypass: str) -> bool:
    """Whether the ``bypass`` of a node or a rule says how to skip it."""
    return bypass.strip().lower() not in ("", "none")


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


def draw_arrow(points: Sequence[Point]) -> str:
    """A line of level and upright parts through ``points``, with its arrowhead."""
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
    back = (x - dx * _HEAD_LENGTH, y - dy * _HEAD_LENGTH)
    head = (
        (x, y),
        (back[0] - dy * _HEAD_HALF, back[1] - dx * _HEAD_HALF),
        (back[0] + dy * _HEAD_HALF, back[1] + dx * _HEAD_HALF),
    )
    # The line stops where the arrowhead begins, or it would show beside the tip.
    path, tip = (
        "L".join(f"{num(a)} {num(b)}" for a, b in part) for part in ((*corners[:-1], back), head)
    )
    return f'<path class="d-line" d="M{path}"/><path class="d-head" d="M{tip}z"/>'


def open_node(style: str, name: str, area: str) -> str:
    """The start of a node's group, which is a button if it leads to an area."""
    click = (
        f' data-area="{html.escape(area)}" tabindex="0" role="button" '
        f'aria-label="{escape_text(name)}"'
        if area.strip()
        else ""
    )
    return f'<g class="{style}"{click}><title>{escape_text(name)}</title>'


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
