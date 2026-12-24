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
from itertools import product

from atlas.analysis.system_map import SystemMap
from atlas.blueprint.spec import (
    ArchitectureDiagram,
    BlueprintNotes,
    FlowchartDiagram,
    Omission,
    notes_from_blueprint,
)
from atlas.common.text import escape_text, text_width, wrap_text
from atlas.output.arch_view import architecture_legend
from atlas.output.flow_view import flowchart_legend, note_is_drawn
from atlas.output.markdown import markdown_text
from atlas.output.svg import Swatch, can_be_bypassed, num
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


@dataclass(frozen=True)
class Section:
    title: str
    items: tuple[str, ...]
    bullet: str = "•"
    is_statement: bool = False  # one sentence about the section, not an item to count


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
    guarantees = [
        (
            f"{rule.text.rstrip('. ')} unless {rule.bypass}"
            if can_be_bypassed(rule.bypass)
            else rule.text
        )
        for rule in notes.guarantees
    ]
    return DiagramNotes(
        tuple(architecture_legend(diagram)),
        "",
        _filled(
            _bypasses((node.title, node.bypass) for node in diagram.nodes),
            _left_out(notes, diagram, lambda o: bool(o.node) or not o.flow_node),
            Section("Guarantees", tuple(guarantees)),
            Section("Import loop", tuple(", ".join(tangle) for tangle in loops)),
        ),
        origin_line(diagram, notes, origin),
    )


def flowchart_notes(
    diagram: FlowchartDiagram, arch_spec: dict | None, origin: Origin
) -> DiagramNotes:
    """The notes of a flowchart. Raises ``ValueError`` for an invalid blueprint."""
    notes = _blueprint_notes(arch_spec)
    return DiagramNotes(
        tuple(flowchart_legend(diagram)),
        "" if note_is_drawn(diagram) else diagram.note,
        _filled(
            _bypasses((node.label, node.bypass) for node in diagram.nodes),
            _left_out(notes, diagram, lambda o: bool(o.flow_node) or not o.node),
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


def _bypasses(nodes: Iterable[tuple[str, str]]) -> Section:
    # The bullet is the mark that the titles of these nodes have in the drawing.
    return Section(
        "Can be bypassed",
        tuple(f"{title}: {bypass}" for title, bypass in nodes if can_be_bypassed(bypass)),
        "*",
    )


def _left_out(
    notes: BlueprintNotes,
    diagram: ArchitectureDiagram | FlowchartDiagram,
    belongs: Callable[[Omission], bool],
) -> Section:
    if notes.omitted is None:
        # Without a blueprint, the line on the origin says so.
        stated = (_UNDECLARED,) if diagram.source == "blueprint" else ()
        return Section("Left out", stated, "", is_statement=True)
    return Section(
        "Left out", tuple(f"{o.what}: {o.reason}" for o in _sorted(notes.omitted) if belongs(o))
    )


def _sorted(omitted: Iterable[Omission]) -> list[Omission]:
    return sorted(omitted, key=lambda omission: _FIRST_KINDS.get(omission.kind, 2))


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
            [(o.kind, o.what, o.reason, o.where) for o in _sorted(notes.omitted)],
        )
    elif notes.omitted is not None:
        lines += ["", "The blueprint states that nothing is left out."]
    elif "blueprint" in (architecture.source, flow.source):
        lines += ["", "### Left out", "", _UNDECLARED]
    lines += _table(
        "Can be bypassed",
        ("Diagram", "Node", "How"),
        [
            (name, title, bypass)
            for name, nodes in (
                ("Architecture", [(node.title, node.bypass) for node in architecture.nodes]),
                ("Flow", [(node.label, node.bypass) for node in flow.nodes]),
            )
            for title, bypass in nodes
            if can_be_bypassed(bypass)
        ],
    )
    lines += _table(
        "Guarantees",
        ("Rule", "Unless", "Where"),
        [
            (rule.text, rule.bypass if can_be_bypassed(rule.bypass) else "", rule.where)
            for rule in notes.guarantees
        ],
    )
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
_MAX_ITEMS = 6  # of a section, and of the legend, on a figure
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
    sections = list(notes.sections)
    if notes.note:
        sections.append(Section("Note", (notes.note,), ""))
    inner = width - 2 * _SIDE
    head, head_height = _legend(notes.legend, inner)
    origin = wrap_text(notes.origin, inner, _SIZE)
    fixed = _TOP + head_height + len(origin) * _LINE + _BOTTOM
    for limits in _limits(sections, inner):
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


def _limits(sections: Sequence[Section], width: float) -> Iterator[list[int]]:
    """How many items to show of each section, from the most that a figure may have to none.

    The section that takes the most room goes first, down to one item. After that the first
    sections, which matter most, keep theirs for as long as they can.
    """
    limits = [min(_MAX_ITEMS, len(section.items)) for section in sections]
    while any(limit > 1 for limit in limits):
        yield limits
        heights = _arranged(sections, limits, width)[1]
        longer = [index for index, limit in enumerate(limits) if limit > 1]
        limits[max(longer, key=lambda index: heights[index])] -= 1
    for choice in product(*((1,) if section.is_statement else (1, 0) for section in sections)):
        yield list(choice)


def _text(x: float, y: float, style: str, text: str) -> str:
    return f'<text class="{style}" x="{num(x)}" y="{num(y)}">{escape_text(text)}</text>'


def _more(count: int) -> str:
    return f"and {count} more in the report"


def _legend(swatches: Sequence[Swatch], width: float) -> tuple[str, float]:
    """The legend in as many rows as it takes, and its height with the gap below it.

    Like a section, it has at most ``_MAX_ITEMS``, and says how many more there are.
    """
    if not swatches:
        return "", 0
    row = 20
    parts = [_text(_SIDE, _TOP + 14, "n-label", "Legend")]
    start = x = text_width("Legend", _SIZE) + 12
    y = _TOP
    for swatch in swatches[:_MAX_ITEMS]:
        needed = swatch.width + 6 + text_width(swatch.text, _SIZE)
        if x > start and x + needed > width:
            x, y = start, y + row
        # As in a page, the swatch is a drawing of its own and not a part of the diagram.
        parts.append(
            f'<svg class="{swatch.style}" x="{num(_SIDE + x)}" '
            f'y="{num(y + (row - swatch.height) / 2)}" width="{swatch.width}" '
            f'height="{swatch.height}">{swatch.shape}</svg>'
            + _text(_SIDE + x + swatch.width + 6, y + 14, "n-text n-muted", swatch.text)
        )
        x += needed + 12
    rest = len(swatches) - _MAX_ITEMS
    if rest > 0:
        more = _more(rest)
        if x > start and x + text_width(more, _SIZE) > width:
            x, y = start, y + row
        parts.append(_text(_SIDE + x, y + 14, "n-text n-muted", more))
    return "\n".join(parts), y + row - _TOP + _BLOCK_GAP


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
