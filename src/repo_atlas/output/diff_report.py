"""Write down what changed between two Git refs, as Markdown or as an HTML page.

What changed comes from ``analysis.diff``. Its names and paths are untrusted, so everything
is escaped for the format that it is written into.
"""

from __future__ import annotations

from dataclasses import dataclass

from repo_atlas.analysis.diff import ArchDiff
from repo_atlas.common.text import escape_text
from repo_atlas.output.design import DesignProfile
from repo_atlas.output.html_report import html_page, html_table, table_row
from repo_atlas.output.markdown import markdown_text, mermaid_ids, mermaid_label

_MAX_MARKDOWN_ROWS = 50  # of each table, as the comments of a pull request have a limit


@dataclass(frozen=True)
class _Section:
    """A table of the report, in plain text."""

    title: str
    headings: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


def _sections(diff: ArchDiff) -> list[_Section]:
    """The tables that have something to say."""
    edges = [(*edge, "added") for edge in diff.area_edges_added]
    edges += [(*edge, "removed") for edge in diff.area_edges_removed]
    cycles = [(", ".join(cycle), "introduced") for cycle in diff.cycles_added]
    cycles += [(", ".join(cycle), "resolved") for cycle in diff.cycles_removed]
    areas = [(name, "added", "", "") for name in diff.areas_added]
    areas += [(name, "removed", "", "") for name in diff.areas_removed]
    areas += [
        (
            area.name,
            "changed",
            _numbers(area.base_files, area.head_files),
            _numbers(area.base_lines, area.head_lines),
        )
        for area in diff.areas_changed
    ]
    modules = [(name, "added") for name in diff.modules_added]
    modules += [(name, "removed") for name in diff.modules_removed]
    sections = [
        _Section("Import cycles", ("Modules", "Change"), tuple(cycles)),
        _Section("Areas", ("Area", "Change", "Files", "Lines"), tuple(areas)),
        _Section("Cross-area imports", ("From", "To", "Change"), tuple(edges)),
        _Section("Modules", ("Module", "Change"), tuple(modules)),
        _Section("Unmapped files", ("File",), tuple((path,) for path in diff.unmapped_files)),
    ]
    return [section for section in sections if section.rows]


def _numbers(base: int, head: int) -> str:
    return str(head) if base == head else f"{base} → {head} ({head - base:+d})"


def _counts(diff: ArchDiff) -> list[tuple[str, int, int]]:
    """What was compared, and how many of it were added and removed."""
    return [
        ("Areas", len(diff.areas_added), len(diff.areas_removed)),
        ("Modules", len(diff.modules_added), len(diff.modules_removed)),
        ("Cross-area imports", len(diff.area_edges_added), len(diff.area_edges_removed)),
        ("Import cycles", len(diff.cycles_added), len(diff.cycles_removed)),
    ]


def _render_delta_mermaid(diff: ArchDiff) -> str:
    """The areas and the imports between them that were added or removed."""
    lines = ["flowchart LR"]
    changes = dict.fromkeys(diff.areas_added, "added")
    changes |= dict.fromkeys(diff.areas_removed, "removed")
    edges = [(edge, "added") for edge in diff.area_edges_added]
    edges += [(edge, "removed") for edge in diff.area_edges_removed]
    node_ids = mermaid_ids("a", [*changes, *(name for edge, _ in edges for name in edge)])
    if not node_ids:
        return "\n".join([*lines, '    empty["No areas or imports between them changed"]'])

    for name, node in node_ids.items():
        label = f"{name} ({changes[name]})" if name in changes else name
        lines.append(f"    {node}[{mermaid_label(label)}]")
    for (source, target), change in edges:
        arrow = "==>" if change == "added" else "-.->"
        lines.append(f"    {node_ids[source]} {arrow}|{change}| {node_ids[target]}")
    for change, style, color in (
        ("added", "fill:#e3f4e8,stroke:#1e7d3c,stroke-width:2px,color:#143d22", "#1e7d3c"),
        (
            "removed",
            "fill:#fde2e2,stroke:#c0392b,stroke-width:2px,stroke-dasharray:4 3,color:#611",
            "#c0392b",
        ),
    ):
        nodes = [node for name, node in node_ids.items() if changes.get(name) == change]
        if nodes:
            lines.append(f"    classDef {change} {style}")
            lines.append(f"    class {','.join(nodes)} {change}")
        # linkStyle counts edges in order.
        links = [str(index) for index, (_, what) in enumerate(edges) if what == change]
        if links:
            lines.append(f"    linkStyle {','.join(links)} stroke:{color},stroke-width:2px")
    return "\n".join(lines)


def render_diff_markdown(diff: ArchDiff) -> str:
    """A report for a comment on a pull request, with a Mermaid diagram of the changes.

    Of long tables only the first rows are shown, with the number of the others.
    """
    lines = [
        f"# Architecture diff: {markdown_text(diff.base_ref)} → {markdown_text(diff.head_ref)}",
        "",
        "| | Added | Removed | Changed |",
        "| --- | ---: | ---: | ---: |",
    ]
    for name, added, removed in _counts(diff):
        changed = len(diff.areas_changed) if name == "Areas" else ""
        lines.append(f"| {name} | {added} | {removed} | {changed} |")
    lines += ["", f"Unmapped files: {len(diff.unmapped_files)}"]
    lines += ["", "## Area changes", "", "```mermaid", _render_delta_mermaid(diff), "```"]
    for section in _sections(diff):
        lines += ["", f"## {section.title}", ""]
        lines.append(f"| {' | '.join(section.headings)} |")
        lines.append(f"|{' --- |' * len(section.headings)}")
        lines += [
            f"| {' | '.join(map(markdown_text, row))} |"
            for row in section.rows[:_MAX_MARKDOWN_ROWS]
        ]
        more = len(section.rows) - _MAX_MARKDOWN_ROWS
        if more > 0:
            lines += ["", f"… and {more} more"]
    return "\n".join(lines) + "\n"


# Added to the style sheet of the reports.
_DIFF_CSS = """
.chips { grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); margin: 0; }
.card-box + .card-box { margin-top: 0; }
"""


def render_diff_html(diff: ArchDiff, profile: DesignProfile) -> str:
    """A single-file report without script or network access, in the design of ``profile``."""
    title = f"Architecture diff: {escape_text(diff.base_ref)} → {escape_text(diff.head_ref)}"
    chips = [
        (f"+{added} / −{removed}", name, name == "Import cycles" and diff.has_new_cycles)
        for name, added, removed in _counts(diff)
    ]
    chips.append((str(len(diff.areas_changed)), "Areas changed in size", False))
    chips.append((str(len(diff.unmapped_files)), "Unmapped files", bool(diff.unmapped_files)))
    summary = "\n".join(
        f'<li class="chip{" alert" if alert else ""}"><strong>{number}</strong>{name}</li>'
        for number, name, alert in chips
    )
    sections = "\n".join(
        f'<section class="card-box">\n<h2>{section.title}</h2>\n'
        + html_table(section.headings, [table_row(map(escape_text, row)) for row in section.rows])
        + "\n</section>"
        for section in _sections(diff)
    )
    if not sections:
        sections = '<p class="note">The architecture did not change.</p>'
    main = f'<ul class="chips">\n{summary}\n</ul>\n{sections}'
    return html_page(title, profile, main, css=_DIFF_CSS)
