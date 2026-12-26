"""Draw the service blueprint of a blueprint: what a customer meets, and what is behind it.

``build_service_blueprint_diagram`` takes the diagram from the blueprint, and
``render_service_blueprint_panel`` draws it as an HTML fragment. As in ``flow_view``, every
text is untrusted and is escaped where it is written.

Stages are columns of the same width and layers are rows. What the customer cannot see is
below the line of visibility, the only strong line.
"""

from __future__ import annotations

import html

from atlas.blueprint.spec import (
    SERVICE_BLUEPRINT_LAYERS,
    ServiceBlueprintCell,
    ServiceBlueprintDiagram,
    ServiceBlueprintStage,
    service_blueprint_from_blueprint,
)
from atlas.common.text import clean_text, escape_text, wrap_text
from atlas.output.svg import Swatch, diagram_panel, fit_mono, fit_text, num, open_node, shape_swatch
from atlas.output.swimlane_view import EYEBROW_CSS, with_note


def build_service_blueprint_diagram(arch_spec: dict | None) -> ServiceBlueprintDiagram | None:
    """The service blueprint of a blueprint, or None if it has none.

    Raises ``ValueError`` if the blueprint has one that is not valid.
    """
    if arch_spec is None or "service_blueprint" not in arch_spec:
        return None
    return service_blueprint_from_blueprint(arch_spec["service_blueprint"])


_MARGIN = 32
_LABELS = 112  # the width on the left for the names of the layers
_COLUMN, _GAP = 176, 16  # a cell, and the space to the next
_PADDING = 12
_ROW_GAP = 14  # from the cells of a layer to the line or the layer below
_TITLE_LINE, _DETAIL_LINE = 18, 18
_MAX_LINES = 3  # of a name
_MIN_CELL = 52
_HEADER_GAP = 14

# The line above a layer, and its width. There is none between the evidence and the customer.
_LINES = {
    "frontstage": ("interaction", 1),
    "backstage": ("visibility", 2),
    "support": ("internal-interaction", 1),
}
_BEHIND = ("backstage", "support")

# "grid" in the class of a line tells ``layout_check`` that it is no arrow.
_CSS = (
    EYEBROW_CSS
    + """
.canvas-card .b-grid { fill: none; stroke: var(--rule-solid); }
.canvas-card .b-visibility-grid { fill: none; stroke: var(--ink); }
.canvas-card .b-behind .d-box { fill: var(--paper-alt); }
"""
)


def _title_lines(text: str) -> list[str]:
    """``text`` as lines of markup, of which the last is cut off if there are too many."""
    room = _COLUMN - 2 * _PADDING
    lines = wrap_text(text, room, 15)
    kept = [html.escape(line) for line in lines[:_MAX_LINES]]
    if len(lines) > _MAX_LINES:
        kept[-1] = fit_text(" ".join(lines[_MAX_LINES - 1 :]), room, 15)
    return kept


def _cell_height(cell: ServiceBlueprintCell) -> int:
    text = len(_title_lines(cell.name)) * _TITLE_LINE + bool(cell.detail) * _DETAIL_LINE
    return max(_MIN_CELL, text + 2 * _PADDING)


def render_service_blueprint_panel(
    diagram: ServiceBlueprintDiagram, *, in_report: bool = False
) -> str:
    """``diagram`` as an HTML fragment with its own style sheet.

    It needs the CSS variables of a profile, see ``design.render_tokens_css``. The panel is the
    same with ``in_report``, as cells lead to no area and have no arrows between them.
    """
    lefts = {
        stage.id: _MARGIN + _LABELS + number * (_COLUMN + _GAP)
        for number, stage in enumerate(diagram.stages)
    }
    right = _MARGIN + _LABELS + len(lefts) * (_COLUMN + _GAP) - _GAP
    header = max(len(_title_lines(stage.label)) for stage in diagram.stages) * _TITLE_LINE
    parts = [_stage_svg(stage, lefts[stage.id], _MARGIN + header) for stage in diagram.stages]
    y: float = _MARGIN + header + _HEADER_GAP
    for layer in SERVICE_BLUEPRINT_LAYERS:
        cells = [cell for cell in diagram.cells if cell.layer == layer]
        if not cells:
            continue
        if layer in _LINES:
            role, width = _LINES[layer]
            style = "b-visibility-grid" if role == "visibility" else "b-grid"
            parts.append(
                f'<path class="{style}" data-role="{role}" stroke-width="{width}" '
                f'd="M{_MARGIN} {num(y)}L{num(right)} {num(y)}"/>'
            )
            y += _ROW_GAP
        height = max(map(_cell_height, cells))
        cells.sort(key=lambda cell: lefts[cell.stage])
        parts += [
            f'<g data-layer="{layer}"><text class="d-mono d-eyebrow" x="{_MARGIN}" '
            f'y="{num(y + height / 2 + 4)}">{layer.upper()}</text>',
            *(_cell_svg(cell, lefts[cell.stage], y, height) for cell in cells),
            "</g>",
        ]
        y += height + _ROW_GAP
    size = right + _MARGIN, y - _ROW_GAP + _MARGIN
    legend = "Legend · Row carries layer"
    panel = diagram_panel(_CSS, "Service blueprint", *size, parts, legend, _swatches())
    return with_note(panel, diagram.note)


def _stage_svg(stage: ServiceBlueprintStage, left: float, bottom: float) -> str:
    """The header of a stage, whose last line is at the same height as those of the others."""
    lines = _title_lines(stage.label)
    texts = "".join(
        f'<text class="d-title" x="{num(left + _COLUMN / 2)}" '
        f'y="{num(bottom - (len(lines) - number) * _TITLE_LINE + 14)}" '
        f'text-anchor="middle">{line}</text>'
        for number, line in enumerate(lines)
    )
    return (
        f'<g data-stage="{html.escape(stage.id)}"><title>{escape_text(stage.label)}</title>'
        f"{texts}</g>"
    )


def _cell_svg(cell: ServiceBlueprintCell, left: float, top: float, height: float) -> str:
    style = "b-behind" if cell.layer in _BEHIND else "d-plain"
    name = ": ".join(text for text in (cell.name, cell.detail) if text)
    focal = ' data-focal="true"' if cell.focal else ""
    data = (
        f' data-stage="{html.escape(cell.stage)}" '
        f'data-name="{html.escape(clean_text(cell.name))}"{focal}>'
    )
    # The first ">" ends the group itself, as all texts are escaped.
    group = open_node("d-focal" if cell.focal else style, name, "").replace(">", data, 1)
    lines = _title_lines(cell.name)
    room = _COLUMN - 2 * _PADDING
    x = num(left + _PADDING)
    y = top + (height - len(lines) * _TITLE_LINE - bool(cell.detail) * _DETAIL_LINE) / 2 + 14
    texts = [
        f'<text class="d-title" x="{x}" y="{num(y + number * _TITLE_LINE)}">{line}</text>'
        for number, line in enumerate(lines)
    ]
    if cell.detail:
        texts.append(
            f'<text class="d-mono" x="{x}" y="{num(y + len(lines) * _TITLE_LINE)}">'
            f"{html.escape(fit_mono(cell.detail, room))}</text>"
        )
    return (
        f'{group}<rect class="d-box" x="{num(left)}" y="{num(top)}" width="{_COLUMN}" '
        f'height="{num(height)}"/>{"".join(texts)}</g>'
    )


def _swatches() -> list[Swatch]:
    box = '<rect class="d-box" x="1" y="1" width="22" height="12"/>'
    line = '<path class="b-visibility-grid" stroke-width="2" d="M0 7L24 7"/>'
    return [
        shape_swatch("b-line", line, "Visibility line"),
        shape_swatch("b-behind", box, "Backstage layer"),
        shape_swatch("d-focal", box, "Focal cell"),
    ]
