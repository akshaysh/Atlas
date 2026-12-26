"""Draw the layers of a blueprint: what stands on what, as bands from top to bottom.

``build_layer_stack_diagram`` takes the diagram from the blueprint, and
``render_layer_stack_panel`` draws it as an HTML fragment. As in ``flow_view``, every text is
untrusted and is escaped where it is written.
"""

from __future__ import annotations

import html

from atlas.blueprint.spec import LayerBand, LayerStackDiagram, layers_from_blueprint
from atlas.common.text import clean_text, escape_text, wrap_text
from atlas.output.svg import (
    Swatch,
    diagram_panel,
    draw_arrow,
    fit_mono,
    fit_text,
    num,
    open_node,
    shape_swatch,
)
from atlas.output.swimlane_view import EYEBROW_CSS, EYEBROW_ROOM, with_note


def build_layer_stack_diagram(arch_spec: dict | None) -> LayerStackDiagram | None:
    """The layers of a blueprint, or None if it has none.

    Raises ``ValueError`` if the blueprint has some that are not valid.
    """
    if arch_spec is None or "layers" not in arch_spec:
        return None
    return layers_from_blueprint(arch_spec["layers"])


_MARGIN = 32
_SIDE = 152  # on the left of the bands, for the direction
_ARROW_GAP = 20  # from the arrow of the direction to the bands
_WIDTH, _HEIGHT = 840, 64
_PADDING = 20
_TAG, _NAME, _SUBLABEL = 88, 320, 352  # the widths of the texts
_LINE = 18
_MAX_LINES = 2

# "grid" in the class of the dividers tells ``layout_check`` that they are no arrows. A band is
# half a pixel smaller than its place on each side, so that no fill covers a divider.
_CSS = (
    EYEBROW_CSS
    + """
.canvas-card .l-grid { fill: none; stroke: var(--rule-solid); stroke-width: 1; }
.canvas-card .l-band .d-box { stroke: none; }
"""
)


def _lines(text: str, width: float, size: float) -> list[str]:
    """``text`` as at most two lines of markup, of which the second may be cut off."""
    lines = wrap_text(text, width, size)
    if len(lines) <= _MAX_LINES:
        return [html.escape(line) for line in lines]
    return [html.escape(lines[0]), fit_text(" ".join(lines[1:]), width, size)]


def render_layer_stack_panel(diagram: LayerStackDiagram, *, in_report: bool = False) -> str:
    """``diagram`` as an HTML fragment with its own style sheet.

    It needs the CSS variables of a profile, see ``design.render_tokens_css``. A layer with an
    area has its name in ``data-area``, as the cards of the map do. ``in_report`` adds what the
    script of the report needs.
    """
    has_side = bool(diagram.direction or diagram.direction_label)
    left = _MARGIN + (_SIDE if has_side else 0)
    right, bottom = left + _WIDTH, _MARGIN + len(diagram.layers) * _HEIGHT
    dividers = "".join(
        f"M{left} {_MARGIN + number * _HEIGHT}H{right}" for number in range(1, len(diagram.layers))
    )
    frame = f"M{left} {_MARGIN}H{right}V{bottom}H{left}z"
    parts = [f'<path class="l-grid" d="{frame}{dividers}"/>']
    if has_side:
        parts.append(_direction_svg(diagram, left - _ARROW_GAP, bottom))
    parts += [
        _band_svg(layer, left, _MARGIN + number * _HEIGHT, number if in_report else None)
        for number, layer in enumerate(diagram.layers)
    ]
    legend = "Legend · Position carries order"
    swatches = _swatches(diagram)
    panel = diagram_panel(
        _CSS, "Layers", right + _MARGIN, bottom + _MARGIN, parts, legend, swatches
    )
    return with_note(panel, diagram.note)


def _direction_svg(diagram: LayerStackDiagram, x: float, bottom: float) -> str:
    """The arrow beside the bands, if they have a direction, with its label on the left."""
    label = clean_text(diagram.direction_label)
    title = ": ".join(text for text in (diagram.direction.capitalize(), label) if text)
    parts = [f'<g data-direction="{diagram.direction}"><title>{escape_text(title)}</title>']
    if diagram.direction:
        ends = [(x, float(_MARGIN)), (x, bottom)]
        parts.append(draw_arrow(ends if diagram.direction == "down" else ends[::-1]))
    if label:
        room = x - 12 - _MARGIN
        text = html.escape(fit_mono(label.upper(), room * EYEBROW_ROOM))
        parts.append(
            f'<text class="d-mono d-eyebrow" x="{num(x - 12)}" '
            f'y="{num((_MARGIN + bottom) / 2 + 4)}" text-anchor="end">{text}</text>'
        )
    return "".join([*parts, "</g>"])


def _band_svg(layer: LayerBand, left: float, top: float, number: int | None) -> str:
    name = ": ".join(text for text in (layer.tag, layer.name, layer.sublabel) if text)
    tag = html.escape(fit_mono(clean_text(layer.tag).upper(), _TAG * EYEBROW_ROOM))
    middle = top + _HEIGHT / 2
    parts = [
        open_node("d-focal" if layer.focal else "l-band", name, layer.area, number),
        f'<rect class="d-box" x="{num(left + 0.5)}" y="{num(top + 0.5)}" '
        f'width="{_WIDTH - 1}" height="{_HEIGHT - 1}"/>',
        f'<text class="d-mono d-eyebrow" x="{num(left + _PADDING)}" y="{num(middle + 4)}">'
        f"{tag}</text>",
    ]
    for style, text, room, size, x, anchor in (
        ("d-title", layer.name, _NAME, 15, left + _PADDING + _TAG + _PADDING, "start"),
        ("d-sub", layer.sublabel, _SUBLABEL, 12, left + _WIDTH - _PADDING, "end"),
    ):
        lines = _lines(text, room, size)
        y = middle - len(lines) * _LINE / 2 + 14
        parts += [
            f'<text class="{style}" x="{num(x)}" y="{num(y + index * _LINE)}" '
            f'text-anchor="{anchor}">{line}</text>'
            for index, line in enumerate(lines)
        ]
    return "".join([*parts, "</g>"])


def _swatches(diagram: LayerStackDiagram) -> list[Swatch]:
    """The kinds of layers that are drawn, and the direction."""
    shape = '<rect class="d-box" x="1" y="1" width="22" height="12"/>'
    swatches = [
        shape_swatch(style, shape, text)
        for focal, style, text in ((False, "d-plain", "Layer"), (True, "d-focal", "Focal layer"))
        if any(layer.focal == focal for layer in diagram.layers)
    ]
    if diagram.direction:
        ends = [(12.0, 0.0), (12.0, 14.0)]
        arrow = draw_arrow(ends if diagram.direction == "down" else ends[::-1])
        swatches.append(shape_swatch("l-direction", arrow, "Direction"))
    return swatches
