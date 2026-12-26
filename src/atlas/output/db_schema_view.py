"""Draw the database schema of a blueprint: its tables, and which column refers to which.

As in ``flow_view``, every text is untrusted and is escaped where it is written.

The layout is that of ``data_model_view``, but each line meets a table at the row of its
column. The accent is only for ``ON DELETE CASCADE``: for the line, and for the header of the
table with the foreign key, whose rows are deleted along with others.
"""

from __future__ import annotations

import math

from atlas.blueprint.spec import (
    DbForeignKey,
    DbSchemaDiagram,
    DbTable,
    db_schema_from_blueprint,
)
from atlas.common.text import clean_text, counted, escape_text, text_width
from atlas.output.data_model_view import (
    Card,
    Link,
    LinkEnd,
    band,
    draw_mono,
    draw_rect,
    lay_out,
    mono_room,
)
from atlas.output.svg import (
    Swatch,
    diagram_panel,
    draw_arrow,
    draw_pill,
    fit_mono,
    fit_text,
    line_swatch,
    node_ends,
    num,
    open_node,
    pill_width,
    shape_swatch,
)
from atlas.output.swimlane_view import EYEBROW_CSS, EYEBROW_ROOM, with_note


def build_db_schema_diagram(arch_spec: dict | None) -> DbSchemaDiagram | None:
    """The database schema of a blueprint, if it has one; ``ValueError`` if that is not valid."""
    if arch_spec is None or "db_schema" not in arch_spec:
        return None
    return db_schema_from_blueprint(arch_spec["db_schema"])


# -- Tables ----------------------------------------------------------------

# Where PostgreSQL, SQL Server and SQLite put a table that names no schema.
_DEFAULT_SCHEMAS = ("", "public", "dbo", "main")
_HEADER = 36
_ROW = 24
_INDEX, _INDEX_BOTTOM = 20, 6
_PADDING = 12
_BADGE_HEIGHT = 16
_TAG_WIDTH, _CHIP_WIDTH, _CHIP_GAP = 44, 22, 4
_GAP = 12  # between the name, the constraints and the type of a column
_WIDTHS = (240, 360)  # the least, and the most for a name or an index
_NAME_TEXT, _TYPE_TEXT = 170, 130
_CONSTRAINTS = {"PK": "Primary key", "FK": "Foreign key", "UQ": "Unique", "NN": "Not null"}


def _full_name(table: DbTable) -> str:
    schema = table.schema.strip()
    name = table.name.strip()
    if schema and not name.casefold().startswith(f"{schema.casefold()}."):
        return clean_text(f"{schema}.{name}")
    return clean_text(name)


def _group(table: DbTable) -> str:
    """The schema that the table is framed with, or "" for a default one."""
    schema = clean_text(table.schema)
    return "" if schema.casefold() in _DEFAULT_SCHEMAS else schema


def _names_width(table: DbTable) -> float:
    """The width of the longest name, after which all constraints start."""
    return max(mono_room(fit_mono(column.name, _NAME_TEXT)) for column in table.columns)


def _table_card(table: DbTable) -> Card:
    least, most = _WIDTHS
    title = text_width(_full_name(table), 15) + _TAG_WIDTH + 8
    texts = [title, *(mono_room(index) for index in table.indexes)]
    rest = [
        len(column.constraints) * (_CHIP_WIDTH + _CHIP_GAP)
        + (_GAP - _CHIP_GAP if column.constraints else 0)
        + mono_room(fit_mono(column.sql_type, _TYPE_TEXT))
        for column in table.columns
    ]
    row = _names_width(table) + _GAP + max(rest)
    width = max(least, min(most, max(texts) + 2 * _PADDING), row + 2 * _PADDING)
    height = _HEADER + _ROW * (len(table.columns) + (table.hidden_columns > 0))
    if table.indexes:
        height += _ROW + _INDEX * len(table.indexes) + _INDEX_BOTTOM
    return Card(math.ceil(width), height, _group(table))


def _anchor(table: DbTable, name: str) -> float:
    """The center of the row of a column, below the top of its table."""
    number = [column.name for column in table.columns].index(name)
    return _HEADER + _ROW * number + _ROW / 2


# -- Panel -----------------------------------------------------------------

# "bg", "badge" and "group" in a class tell ``layout_check`` what is no box of its own. The
# accent is that of focal boxes, as --accent is the color of all lines in some profiles.
_CSS = """
.canvas-card .t-band { fill: var(--paper-alt); stroke: var(--rule-solid); stroke-width: 1; }
.canvas-card .d-focal .t-band { fill: var(--focus); stroke: var(--focus-edge); }
.canvas-card .t-tag-badge { fill: none; stroke: var(--muted); stroke-width: 1; }
.canvas-card .d-focal .t-tag-badge { stroke: var(--focus-edge); }
.canvas-card .t-row-bg { fill: var(--paper-alt); opacity: 0.5; }
.canvas-card .t-column { fill: var(--ink); }
.canvas-card .t-chip-badge { fill: var(--paper); stroke: var(--rule-solid); stroke-width: 1; }
.canvas-card .t-rule { fill: none; stroke: var(--rule-solid); stroke-width: 1; }
.canvas-card .t-schema-group { fill: none; stroke: var(--structure); stroke-width: 1;
  stroke-dasharray: 5 4; }
.canvas-card .t-cascade .d-line { stroke: var(--focus-edge); }
.canvas-card .t-cascade .d-head { fill: var(--focus-edge); }
.canvas-card .t-cascade .d-pill { stroke: var(--focus-edge); }
.canvas-card .t-cascade .d-mono { fill: var(--ink); }
"""


def _is_cascade(key: DbForeignKey) -> bool:
    return key.on_delete == "CASCADE"


def _action(key: DbForeignKey) -> str:
    return f"ON DELETE {key.on_delete}" if key.on_delete else ""


def render_db_schema_panel(diagram: DbSchemaDiagram, *, in_report: bool = False) -> str:
    """``diagram`` as an HTML fragment, see ``render_data_model_panel``."""
    tables = {table.id: table for table in diagram.tables}
    numbers = {name: number for number, name in enumerate(tables)}

    def link_end(table: str, column: str, tag: float = 0) -> LinkEnd:
        return LinkEnd(numbers[table], _anchor(tables[table], column), tag)

    links = [
        Link(
            link_end(key.source_table, key.source_column, pill_width(_action(key))),
            link_end(key.target_table, key.target_column),
        )
        for key in diagram.foreign_keys
    ]
    layout = lay_out([_table_card(table) for table in diagram.tables], links, (8, 8))
    parts = [_schema_svg(frame) for frame in layout.frames()]
    pills = []
    for key, link in zip(diagram.foreign_keys, layout.links, strict=True):
        action = _action(key)
        source, target = _full_name(tables[key.source_table]), _full_name(tables[key.target_table])
        name = f"{source}.{key.source_column} references {target}.{key.target_column}"
        if action:
            name += f", {action}"
        ends = node_ends(link.source.card, link.target.card) if in_report else ""
        style = "t-cascade" if _is_cascade(key) else "t-key"
        parts.append(
            f'<g class="{style}"{ends}><title>{escape_text(name)}</title>'
            f"{draw_arrow(link.points)}</g>"
        )
        if pill := draw_pill(action, link.source.tag_x, link.source.y):
            pills.append(f'<g class="{style}"{ends}>{pill}</g>')
    parts += pills
    cascaded = {key.source_table for key in diagram.foreign_keys if _is_cascade(key)}
    parts += [
        _table_svg(table, card, table.id in cascaded, number if in_report else None)
        for number, (table, card) in enumerate(zip(diagram.tables, layout.cards, strict=True))
    ]
    legend = "Legend · Line joins column to column"
    css, size = EYEBROW_CSS + _CSS, (layout.width, layout.height)
    panel = diagram_panel(css, "Database schema", *size, parts, legend, _swatches(diagram))
    return with_note(panel, diagram.note)


def _schema_svg(frame: Card) -> str:
    shown = fit_mono(frame.group.upper(), (frame.width - 2 * _PADDING) * EYEBROW_ROOM)
    return (
        f'<g class="t-schema"><title>{escape_text(f"Schema {frame.group}")}</title>'
        f"{draw_rect('t-schema-group', frame.x, frame.y, frame.width, frame.height, 8)}"
        f"{draw_mono(shown, frame.x + _PADDING, frame.y + 20, 'd-eyebrow')}</g>"
    )


def _badge(style: str, text: str, x: float, middle: float, width: int) -> str:
    return draw_rect(style, x, middle - _BADGE_HEIGHT / 2, width, _BADGE_HEIGHT, 2) + draw_mono(
        text, x + width / 2, middle + 4, anchor="middle"
    )


def _chip(text: str, x: float, middle: float) -> str:
    return _badge("t-chip-badge", text, x, middle, _CHIP_WIDTH)


def _table_svg(table: DbTable, card: Card, is_cascaded: bool, number: int | None) -> str:
    left, right = card.x + _PADDING, card.x + card.width - _PADDING
    name = _full_name(table)
    middle = card.y + _HEADER / 2
    title_x = left + _TAG_WIDTH + 8
    parts = [
        open_node("d-plain", name, "", number),
        draw_rect("d-box", card.x, card.y, card.width, card.height),
        f'<g class="t-header{" d-focal" if is_cascaded else ""}">{band(card, _HEADER, "t-band")}'
        f"{_badge('t-tag-badge', 'TABLE', left, middle, _TAG_WIDTH)}"
        f'<text class="d-title" x="{num(title_x)}" y="{num(middle + 5)}">'
        f"{fit_text(name, right - title_x, 15)}</text></g>",
    ]
    chips = left + _names_width(table) + _GAP
    y = card.y + _HEADER
    for index, column in enumerate(table.columns):
        middle = y + _ROW / 2
        if index % 2:
            parts.append(draw_rect("t-row-bg", card.x + 1, y, card.width - 2, _ROW))
        parts.append(draw_mono(fit_mono(column.name, _NAME_TEXT), left, middle + 4, "t-column"))
        parts += [
            _chip(constraint, chips + place * (_CHIP_WIDTH + _CHIP_GAP), middle)
            for place, constraint in enumerate(column.constraints)
        ]
        kind = fit_mono(column.sql_type, _TYPE_TEXT)
        parts.append(draw_mono(kind, right, middle + 4, "t-type", "end"))
        y += _ROW
    if table.hidden_columns > 0:
        more = f"+ {counted(table.hidden_columns, 'more column')}"
        parts.append(draw_mono(more, left, y + _ROW / 2 + 4, "t-more"))
        y += _ROW
    if table.indexes:
        parts.append(
            f'<path class="t-rule" d="M{num(card.x)} {num(y)}L{num(card.x + card.width)} '
            f'{num(y)}"/>{draw_mono("INDEXES", left, y + _ROW / 2 + 4, "d-eyebrow")}'
        )
        y += _ROW
        for name in table.indexes:
            shown = fit_mono(name, right - left)
            parts.append(draw_mono(shown, left, y + _INDEX / 2 + 4, "t-index"))
            y += _INDEX
    return "".join([*parts, "</g>"])


def _swatches(diagram: DbSchemaDiagram) -> list[Swatch]:
    shape = draw_rect("d-box", 1, 1, 22, 12)
    header = band(Card(22, 12, x=1, y=1), 5, "t-band")
    cascades = {_is_cascade(key) for key in diagram.foreign_keys}
    swatches = [shape_swatch("d-plain", shape + header, "Table")]
    if True in cascades:
        focal = f'{shape}<g class="d-focal">{header}</g>'
        swatches.append(shape_swatch("d-plain", focal, "Rows deleted by a cascade"))
    if False in cascades:
        swatches.append(line_swatch("t-key", "Foreign key"))
    if True in cascades:
        swatches.append(line_swatch("t-cascade", "On delete cascade"))
    if any(_group(table) for table in diagram.tables):
        frame = draw_rect("t-schema-group", 1, 1, 22, 12, 3)
        swatches.append(shape_swatch("t-schema", frame, "Schema"))
    columns = [column for table in diagram.tables for column in table.columns]
    swatches += [
        Swatch("t-constraint", 24, 18, _chip(constraint, 1, 9), text)
        for constraint, text in _CONSTRAINTS.items()
        if any(constraint in column.constraints for column in columns)
    ]
    return swatches
