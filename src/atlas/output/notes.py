"""What stands with a diagram: how it can be bypassed, what it leaves out, and its origin.

``architecture_notes`` and ``flowchart_notes`` decide what is said. ``draw_notes`` writes it
as SVG for a figure, which may have to show fewer items, ``notes_html`` and ``notes_markdown``
write all of it for the reports. Where a note comes from a blueprint it is untrusted, so each
text is escaped where it is written into the markup.
"""

from __future__ import annotations

import html
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass

from atlas.analysis.system_map import SystemMap
from atlas.blueprint.spec import (
    ArchitectureDiagram,
    BlueprintNotes,
    FlowchartDiagram,
    Guarantee,
    Omission,
    bypass_reason,
    can_be_bypassed,
    notes_from_blueprint,
)
from atlas.common.text import escape_text, text_width, wrap_text
from atlas.output.arch_view import architecture_legend
from atlas.output.flow_view import (
    chart_title,
    flowchart_legend,
    note_is_drawn,
    numbered_details,
)
from atlas.output.markdown import markdown_text, render_chart_mermaid
from atlas.output.svg import Swatch, num, path_name, paths_of
from atlas.project.content import Origin

_AUTHORS = {"agent": "AI-written", "person": "Written by a person"}
_SOURCES = {"story": "Drawn from the story, without a blueprint"}
_AUTOMATIC = "Drawn from the imports, without a blueprint"
_CHECKS = {
    True: "structure and imports checked, completeness not checked",
    False: "not valid: see atlas validate-arch",
    None: "not checked against the code",
}
_UNDECLARED = "Not declared by the blueprint"
_FIRST_KINDS = {"bypass": 0, "failure": 1}
_BYPASS_RANK = 2  # the highest rank of a section


@dataclass(frozen=True)
class Section:
    title: str
    items: tuple[str, ...]
    bullet: str = "•"
    is_statement: bool = False  # one sentence about the section, not an item to count
    rank: int = 0  # where a figure has no room, sections of a lower rank are shortened first
    in_figure: bool = True  # and not only in the reports


@dataclass(frozen=True)
class DiagramNotes:
    legend: tuple[Swatch, ...]
    note: str  # of the flow, unless the drawing shows it itself
    sections: tuple[Section, ...]  # only those with content
    origin: str


# -- Content ---------------------------------------------------------------


def architecture_notes(
    diagram: ArchitectureDiagram,
    system_map: SystemMap,
    arch_spec: dict | None,
    origin: Origin,
) -> DiagramNotes:
    """The notes of an architecture. Raises ``ValueError`` for an invalid blueprint."""
    notes = _blueprint_notes(arch_spec)
    drawn = {node.area for node in diagram.nodes if node.kind != "external"}
    # An automatic diagram has every area, if need be together with others in one box.
    loops = [
        tangle
        for tangle in system_map.tangles
        if diagram.source == "automatic" or drawn.intersection(tangle)
    ]
    return DiagramNotes(
        tuple(architecture_legend(diagram, paths_of(diagram, arch_spec))),
        "",
        _filled(
            *_bypasses([(node.title, node.bypass) for node in diagram.nodes]),
            _left_out(notes, diagram, lambda o: bool(o.node) or not o.flow_node),
            Section("Guarantees", tuple(map(_guarantee, notes.guarantees))),
            Section("Import loop", tuple(", ".join(tangle) for tangle in loops)),
        ),
        origin_line(diagram, notes, origin),
    )


def flowchart_notes(
    diagram: FlowchartDiagram, arch_spec: dict | None, origin: Origin, *, is_detail: bool = False
) -> DiagramNotes:
    """The notes of a flowchart. Raises ``ValueError`` for an invalid blueprint.

    A detail chart has what its own nodes leave out, and the main chart has the rest.
    """
    notes = _blueprint_notes(arch_spec)
    own = {node.id for node in diagram.nodes}
    elsewhere = {node.id for detail in diagram.details for node in detail.diagram.nodes}

    def belongs(omission: Omission) -> bool:
        if is_detail:
            return omission.flow_node in own
        if omission.flow_node:
            return omission.flow_node not in elsewhere
        return not omission.node

    return DiagramNotes(
        tuple(flowchart_legend(diagram, paths_of(diagram, arch_spec))),
        "" if note_is_drawn(diagram) else diagram.note,
        _filled(
            *_bypasses([(node.label, node.bypass) for node in diagram.nodes]),
            _left_out(notes, diagram, belongs),
        ),
        origin_line(diagram, notes, origin),
    )


def origin_line(
    diagram: ArchitectureDiagram | FlowchartDiagram, notes: BlueprintNotes, origin: Origin
) -> str:
    """Who wrote ``diagram``, what was checked, and for which commit."""
    if diagram.source == "blueprint":
        author = _AUTHORS.get(notes.written_by, "Author not stated")
        told = f"{author}; {_CHECKS[origin.valid]}"
    else:
        told = _SOURCES.get(diagram.source, _AUTOMATIC)
    return f"{told}; commit {origin.commit or 'unknown'}"


def _blueprint_notes(arch_spec: dict | None) -> BlueprintNotes:
    return notes_from_blueprint({} if arch_spec is None else arch_spec)


def _filled(*sections: Section) -> tuple[Section, ...]:
    return tuple(section for section in sections if section.items)


def _joined(first: str, second: str) -> str:
    """``first: second``, also if ``first`` is a sentence with a period."""
    return f"{first.rstrip().removesuffix('.')}: {second}"


def _guarantee(rule: Guarantee) -> str:
    if not can_be_bypassed(rule.bypass):
        return rule.text
    text = rule.text.rstrip()
    return f"{text}{'' if text.endswith(('.', '!', '?')) else '.'} Unless: {rule.bypass}"


def _bypasses(nodes: Sequence[tuple[str, str]]) -> tuple[Section, Section]:
    # The bullet is the mark that the titles of these nodes have in the drawing.
    can_be = Section(
        "Can be bypassed",
        tuple(_joined(title, bypass) for title, bypass in nodes if can_be_bypassed(bypass)),
        "*",
        rank=_BYPASS_RANK,
    )
    cannot_be = Section(
        "Cannot be bypassed",
        tuple(_joined(title, why) for title, bypass in nodes if (why := bypass_reason(bypass))),
        in_figure=False,
    )
    return can_be, cannot_be


def _left_out(
    notes: BlueprintNotes,
    diagram: ArchitectureDiagram | FlowchartDiagram,
    belongs: Callable[[Omission], bool],
) -> Section:
    if notes.omitted is None:
        # Without a blueprint, the line on the origin says so.
        stated = (_UNDECLARED,) if diagram.source == "blueprint" else ()
        return Section("Left out", stated, "", is_statement=True, rank=1)
    return Section(
        "Left out",
        tuple(_joined(o.what, o.reason) for o in _sorted(notes.omitted) if belongs(o)),
        rank=1,
    )


def _sorted(omitted: Iterable[Omission]) -> list[Omission]:
    """The important ones first, as a figure has no room for all."""
    return sorted(omitted, key=lambda o: (not o.important, _FIRST_KINDS.get(o.kind, 2)))


# -- Reports ---------------------------------------------------------------


def notes_html(notes: DiagramNotes) -> str:
    """All of ``notes`` but the legend and the note, which the panel of the diagram has."""
    parts = ['<div class="card-box diagram-notes">']
    for section in notes.sections:
        marked = ' class="marked"' if section.bullet == "*" else ""
        content = (
            f"<p>{escape_text(section.items[0])}</p>"
            if section.is_statement
            else f"<ul{marked}>"
            + "".join(f"<li>{escape_text(item)}</li>" for item in section.items)
            + "</ul>"
        )
        parts.append(f"<div><h3>{html.escape(section.title)}</h3>{content}</div>")
    return "\n".join([*parts, f'<p class="origin">{escape_text(notes.origin)}</p>', "</div>"])


def notes_markdown(
    architecture: ArchitectureDiagram,
    flow: FlowchartDiagram,
    arch_spec: dict | None,
    origin: Origin,
) -> str:
    """The section of report.md on both diagrams. Raises ``ValueError`` as the others do."""
    notes = _blueprint_notes(arch_spec)
    lines = ["## What the diagrams leave out", ""]
    first, second = (origin_line(diagram, notes, origin) for diagram in (architecture, flow))
    if first == second:
        lines.append(markdown_text(first))
    else:
        lines += [f"- Architecture: {markdown_text(first)}", f"- Flow: {markdown_text(second)}"]
    if notes.omitted:
        lines += _table(
            "Left out",
            ("Kind", "What", "Reason", "Where"),
            [
                (f"{o.kind}, important" if o.important else o.kind, o.what, o.reason, o.where)
                for o in _sorted(notes.omitted)
            ],
        )
    elif notes.omitted is not None:
        lines += ["", "The blueprint states that nothing is left out."]
    elif "blueprint" in (architecture.source, flow.source):
        lines += ["", "### Left out", "", _UNDECLARED]
    details = numbered_details(flow)
    checks = [
        *(("Architecture", node.title, node.bypass) for node in architecture.nodes),
        *(("Flow", node.label, node.bypass) for node in flow.nodes),
        *(
            (f"Flow, chart {number}", node.label, node.bypass)
            for number, detail in details
            for node in detail.diagram.nodes
        ),
    ]
    lines += _table(
        "Can be bypassed",
        ("Diagram", "Node", "How"),
        [check for check in checks if can_be_bypassed(check[2])],
    )
    lines += _table(
        "Cannot be bypassed",
        ("Diagram", "Node", "Why"),
        [(name, title, why) for name, title, text in checks if (why := bypass_reason(text))],
    )
    lines += _table(
        "Guarantees",
        ("Rule", "Unless", "Where"),
        [
            (rule.text, rule.bypass if can_be_bypassed(rule.bypass) else "", rule.where)
            for rule in notes.guarantees
        ],
    )
    charts = [("Main chart", flow), *((f"Chart {n}", detail.diagram) for n, detail in details)]
    lines += _table(
        "Detail charts of the flow",
        ("Chart", "Title", "Path", "Opened by"),
        [
            (
                str(number),
                detail.title,
                path_name(detail.path, paths_of(flow, arch_spec)),
                ", ".join(
                    f"{node.label} ({name})"
                    for name, chart in charts
                    for node in chart.nodes
                    if node.opens == detail.id
                ),
            )
            for number, detail in details
        ],
    )
    path_names = {path.id: path.name for path in paths_of(flow, arch_spec)}
    chart_numbers = {detail.id: number for number, detail in details}
    for number, detail in details:
        lines += ["", f"#### {markdown_text(chart_title(number, detail))}", ""]
        if detail.diagram.note:
            lines += [f"Note: {markdown_text(detail.diagram.note)}", ""]
        chart = render_chart_mermaid(detail.diagram, path_names, chart_numbers)
        lines += ["```mermaid", chart, "```"]
    return "\n".join(lines)


def _table(title: str, headings: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    """A heading and a table, whose cells cannot start a block of Markdown, or nothing."""
    if not rows:
        return []
    return [
        "",
        f"### {title}",
        "",
        f"| {' | '.join(headings)} |",
        f"|{' --- |' * len(headings)}",
        *(f"| {' | '.join(map(markdown_text, row))} |" for row in rows),
    ]


# -- Figures ---------------------------------------------------------------

NOTES_CSS = """
.canvas-card .n-text { font-size: 12px; }
.canvas-card .n-label { font-size: 12px; font-weight: 600; }
.canvas-card .n-muted { fill: var(--muted); }
.canvas-card .n-frame { fill: none; stroke: var(--rule-solid); stroke-width: 1; }
"""
_MAX_ITEMS = 6  # of a section on a figure
_SIZE = 12
_SIDE, _TOP, _BOTTOM = 32, 16, 14
_LINE, _ITEM_GAP, _BLOCK_GAP = 16, 3, 12
_INDENT = 12
_COLUMN_GAP, _MIN_COLUMN = 28, 300


@dataclass(frozen=True)
class NotesDrawing:
    """Markup for an area that starts at 0, 0, in the pixels that the texts are meant for."""

    height: float
    markup: str
    shown: int  # number of items


@dataclass
class _Block:
    height: float
    texts: list[tuple[float, float, str, str]]  # x, baseline, class, text


def draw_notes(notes: DiagramNotes, width: float, at_most: float | None = None) -> NotesDrawing:
    """``notes`` as SVG of ``width``, with fewer items if it would be higher than ``at_most``.

    What is left out then is counted, and in the report. Without any item left, it is as low
    as it can be, even if that is still too high.
    """
    sections = [section for section in notes.sections if section.in_figure]
    if notes.note:
        sections.append(Section("Note", (notes.note,), ""))
    inner = width - 2 * _SIDE
    head, head_height = _legend(notes.legend, inner)
    origin = wrap_text(notes.origin, inner, _SIZE)
    fixed = _TOP + head_height + len(origin) * _LINE + _BOTTOM
    for limits in _limits(sections, inner, is_fixed=at_most is not None):
        body = _arranged(sections, limits, inner)[0]
        height = fixed + (body.height + _BLOCK_GAP if sections else 0)
        if at_most is None or height <= at_most:
            break
    parts = [head]
    y = _TOP + head_height
    parts += [_text(_SIDE + x, y + down, *rest) for x, down, *rest in body.texts]
    y = height - _BOTTOM - len(origin) * _LINE
    parts += [
        _text(_SIDE, y + (index + 0.75) * _LINE, "n-text n-muted", line)
        for index, line in enumerate(origin)
    ]
    return NotesDrawing(height, "\n".join(part for part in parts if part), sum(limits))


def _limits(sections: Sequence[Section], width: float, *, is_fixed: bool) -> Iterator[list[int]]:
    """How many items to show of each section, from the most that a figure may have to none.

    The sections of one rank are shortened before any of the next, the one that takes the most
    room first. If the height ``is_fixed``, the last rank, the bypasses, starts with all of its
    items, as none may be missing while there is something of a lower rank.
    """
    limits = [
        (
            len(section.items)
            if is_fixed and section.rank == _BYPASS_RANK
            else min(_MAX_ITEMS, len(section.items))
        )
        for section in sections
    ]
    yield list(limits)
    for rank in sorted({section.rank for section in sections}):
        while longer := [
            index
            for index, section in enumerate(sections)
            if section.rank == rank and limits[index] and not section.is_statement
        ]:
            heights = _arranged(sections, limits, width)[1]
            limits[max(longer, key=lambda index: heights[index])] -= 1
            yield list(limits)


def _text(x: float, y: float, style: str, text: str) -> str:
    return f'<text class="{style}" x="{num(x)}" y="{num(y)}">{escape_text(text)}</text>'


def _more(count: int) -> str:
    return f"and {count} more in the report"


def _legend(swatches: Sequence[Swatch], width: float) -> tuple[str, float]:
    """The whole legend in as many rows as it takes, and its height with the gap below it."""
    if not swatches:
        return "", 0
    row = 20
    parts = [_text(_SIDE, _TOP + 14, "n-label", "Legend")]
    start = x = text_width("Legend", _SIZE) + 12
    y = _TOP
    bottom = y + row
    for swatch in swatches:
        needed = swatch.width + 6 + text_width(swatch.text, _SIZE)
        if x > start and x + needed > width:
            x, y = start, bottom
        # Only a name that is too long for a row of its own takes several lines.
        lines = (
            [swatch.text]
            if x + needed <= width
            else wrap_text(swatch.text, width - x - swatch.width - 6, _SIZE)
        )
        bottom = max(bottom, y + row + (len(lines) - 1) * _LINE)
        # As in a page, the swatch is a drawing of its own and not a part of the diagram.
        parts.append(
            f'<svg class="{swatch.style}" x="{num(_SIDE + x)}" '
            f'y="{num(y + (row - swatch.height) / 2)}" width="{swatch.width}" '
            f'height="{swatch.height}">{swatch.shape}</svg>'
            + "".join(
                _text(_SIDE + x + swatch.width + 6, y + 14 + i * _LINE, "n-text n-muted", line)
                for i, line in enumerate(lines)
            )
        )
        x += needed + 12
    return "\n".join(parts), bottom - _TOP + _BLOCK_GAP


def _arranged(
    sections: Sequence[Section], limits: Sequence[int], width: float
) -> tuple[_Block, list[float]]:
    """``sections`` in the number of columns that takes the least height, and the heights."""
    best, best_heights = _Block(0, []), [0.0] * len(sections)
    most = max(1, min(len(sections), int((width + _COLUMN_GAP) // (_MIN_COLUMN + _COLUMN_GAP))))
    for count in range(1, most + 1):
        column = (width - (count - 1) * _COLUMN_GAP) / count
        blocks = [
            _block(section, limit, column) for section, limit in zip(sections, limits, strict=True)
        ]
        filled = [0.0] * count
        texts = []
        for block in blocks:
            index = filled.index(min(filled))
            top = filled[index] + (_BLOCK_GAP if filled[index] else 0)
            texts += [
                (index * (column + _COLUMN_GAP) + x, top + y, style, text)
                for x, y, style, text in block.texts
            ]
            filled[index] = top + block.height
        if count == 1 or max(filled) < best.height:
            best, best_heights = _Block(max(filled), texts), [block.height for block in blocks]
    return best, best_heights


def _block(section: Section, limit: int, width: float) -> _Block:
    """The title and the first ``limit`` items of a section, and how many more there are."""
    texts = [(0.0, 0.75 * _LINE, "n-label", section.title)]
    y = float(_LINE)
    indent = _INDENT if section.bullet else 0
    for item in section.items[:limit]:
        y += _ITEM_GAP
        if section.bullet:
            texts.append((0.0, y + 0.75 * _LINE, "n-text", section.bullet))
        for line in wrap_text(item, width - indent, _SIZE):
            texts.append((indent, y + 0.75 * _LINE, "n-text", line))
            y += _LINE
    rest = len(section.items) - limit
    if rest:
        y += _ITEM_GAP
        texts.append((indent, y + 0.75 * _LINE, "n-text n-muted", _more(rest)))
        y += _LINE
    return _Block(y, texts)
