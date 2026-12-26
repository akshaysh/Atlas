"""Render a :class:`RepoGraph` as the HTML report.

The report has six tabs, each of which answers one question of a reader, and one more for
each optional diagram of the blueprint. Their content comes from ``arch_view``, ``flow_view``,
the views of the optional diagrams, ``system_map`` and ``views``; this module only writes it
down. The report is one file without third-party code or network access, and
its colors and fonts come from a :class:`DesignProfile`.

Every name, path and label comes from the analyzed repository and is therefore
untrusted: it is escaped where it is written into the markup.
"""

from __future__ import annotations

import html
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

from atlas.analysis.models import RepoGraph
from atlas.analysis.system_map import SystemMap, build_map
from atlas.analysis.views import (
    AreaDetailView,
    AtlasViews,
    FactsSummary,
    HealthView,
    IndexRow,
    MainRouteView,
    build_atlas_views,
)
from atlas.blueprint.spec import (
    ArchitectureDiagram,
    ArchNode,
    DataModelEntity,
    FlowchartDiagram,
    FlowNode,
    LayerBand,
    SequenceActor,
    StateNode,
    SwimlaneStep,
    notes_from_blueprint,
)
from atlas.common.text import clean_text, counted, escape_text
from atlas.output.arch_view import build_architecture_diagram, render_architecture_panel
from atlas.output.data_model_view import build_data_model_diagram, render_data_model_panel
from atlas.output.db_schema_view import build_db_schema_diagram, render_db_schema_panel
from atlas.output.design import (
    BUILTIN_PRESETS,
    DesignProfile,
    load_profile,
    render_tokens_css,
)
from atlas.output.flow_view import (
    build_flowchart,
    chart_title,
    numbered_details,
    render_flowchart_panel,
)
from atlas.output.layers_view import build_layer_stack_diagram, render_layer_stack_panel
from atlas.output.map_view import docstring_hints, render_map
from atlas.output.notes import (
    DiagramNotes,
    architecture_notes,
    flowchart_notes,
    notes_html,
    origin_line,
)
from atlas.output.sequence_view import build_sequence_diagram, render_sequence_panel
from atlas.output.service_blueprint_view import (
    build_service_blueprint_diagram,
    render_service_blueprint_panel,
)
from atlas.output.state_view import build_state_machine_diagram, render_state_machine_panel
from atlas.output.svg import _BASE_CSS, paths_of
from atlas.output.swimlane_view import build_swimlane_diagram, render_swimlane_panel
from atlas.project.brief import AtlasBrief
from atlas.project.content import Origin, pyproject_of, scoped_area

# Follows the profile's tokens. Every color here has to be one of those variables.
_CSS = """
*, *::before, *::after { box-sizing: border-box; }
[hidden] { display: none !important; }
body { margin: 0; background: var(--paper); color: var(--ink);
  font: 16px/24px var(--font-body); }
main { display: grid; grid-template-columns: minmax(0, 1fr); gap: 24px; max-width: 1488px;
  margin: 0 auto; padding: 24px; }
h1, h2, h3 { font-family: var(--font-display); font-weight: 500; overflow-wrap: anywhere; }
h2 { margin: 0 0 8px; font-size: 20px; line-height: 28px; }
h3 { margin: 0 0 8px; font-size: 16px; line-height: 24px; }
button, select, input { color: var(--ink); background: var(--surface); font: inherit; }
button, select, summary { cursor: pointer; }
button:focus-visible, summary:focus-visible, select:focus-visible, input:focus-visible {
  outline: 2px solid var(--accent); outline-offset: -2px; }
.topbar { position: sticky; top: 0; z-index: 2; display: flex; gap: 12px; align-items: center;
  height: 52px; padding: 0 24px; background: var(--paper);
  border-bottom: 1px solid var(--rule); }
.mark { flex: none; fill: none; stroke: var(--accent); stroke-width: 1.5; }
.mark .dot { fill: var(--accent); }
.topbar h1 { flex: 0 1 auto; min-width: 0; margin: 0; overflow: hidden; font-size: 17px;
  line-height: 24px; text-overflow: ellipsis; white-space: nowrap; }
.subtitle { flex: 0 1000 auto; min-width: 0; margin: 0; overflow: hidden; color: var(--muted);
  font-size: 13px; text-overflow: ellipsis; white-space: nowrap; }
[role=tablist] { display: flex; flex: none; align-self: stretch; align-items: center;
  max-width: 100%; margin-left: auto; overflow-x: auto; }
[role=tab] { align-self: stretch; padding: 2px 12px 0; border: 0;
  border-bottom: 2px solid var(--paper); background: none; color: var(--muted);
  font-size: 14px; white-space: nowrap; }
[role=tab]:hover { color: var(--ink); }
[role=tab][aria-selected=true] { border-bottom-color: var(--accent); color: var(--ink); }
.tab-gap { flex: none; width: 1px; height: 20px; margin: 0 8px; background: var(--rule-solid); }
.theme-toggle { flex: none; margin-left: 8px; }
.theme-toggle, select, input[type=search] { padding: 3px 12px; border: 1px solid var(--rule);
  border-radius: var(--radius); font-size: 13px; }
.theme-toggle:hover { border-color: var(--accent); }
.note { max-width: 800px; margin: 0 0 12px; color: var(--muted); font-size: 14px; }
.stage { position: relative; overflow: hidden; background: var(--paper);
  border-radius: var(--radius); }
.stage .dots { position: absolute; left: 0; top: 0; width: 100%; height: 100%; }
.stage .dots circle { fill: var(--rule); }
.stage .canvas-card { position: relative; background: none; border: 1px solid var(--rule);
  border-radius: var(--radius); overflow: hidden; }
.stage .diagram-svg { width: 100%; height: auto; max-height: 74vh; }
.stage .legend-bar, .stage .f-note { background: var(--paper); }
.stage .f-note { padding-top: 10px; border-top: 1px solid var(--rule); }
.facts { width: fit-content; max-width: 100%; margin: 0 0 12px; padding: 2px 12px;
  overflow: hidden; background: var(--surface); border: 1px solid var(--rule);
  border-radius: var(--radius); color: var(--muted); font-size: 13px; line-height: 20px;
  text-overflow: ellipsis; white-space: nowrap; font-variant-numeric: tabular-nums; }
.card-box { min-width: 0; padding: 16px 20px; background: var(--surface);
  border: 1px solid var(--rule); border-radius: var(--radius); }
.card-box + .card-box, .stage + .card-box { margin-top: 16px; }
.card-box ul { margin: 0; padding: 0; list-style: none; }
.card-box li { padding: 4px 0; overflow-wrap: anywhere; }
.diagram-notes { display: grid; gap: 16px 28px; font-size: 14px; line-height: 20px;
  grid-template-columns: repeat(auto-fit, minmax(min(300px, 100%), 1fr)); }
.diagram-notes h3 { margin: 0; font-size: 14px; line-height: 20px; }
.diagram-notes p { margin: 0; padding: 4px 0; }
.diagram-notes ul { padding-left: 16px; list-style: disc; }
.diagram-notes .marked { list-style: "* "; }
.diagram-notes .origin { grid-column: 1 / -1; color: var(--muted); overflow-wrap: anywhere; }
.chart { margin-top: 32px; }
.chart, .main-chart { scroll-margin-top: 68px; }
.chart:focus, .main-chart:focus { outline: none; }
.canvas-card [data-node]:focus { outline: none; }
.canvas-card [data-node]:focus-visible .d-box { stroke: var(--accent); stroke-width: 3; }
@media (prefers-reduced-motion: no-preference) {
  .diagram-svg [data-from] { transition: opacity 120ms; }
  .diagram-svg .faded { opacity: 0.15; }
}
.jump { padding: 0; border: 0; background: none; color: var(--accent); text-align: left;
  text-decoration: underline; overflow-wrap: anywhere; }
.jump:hover { background: var(--accent-tint); }
.controls { display: flex; flex-wrap: wrap; gap: 8px 24px; align-items: center;
  margin: 0 0 16px; font-size: 14px; }
.controls label { display: inline-flex; gap: 8px; align-items: center; }
.controls input[type=search] { width: min(360px, 100%); }
.controls .count { margin-left: auto; }
[data-region] + [data-region] { margin-top: 32px; }
.about { margin: 0 0 4px; }
.region { display: grid; grid-template-columns: 1fr 2fr 1fr; gap: 16px; align-items: start;
  margin-top: 16px; }
.region .card-box { margin: 0; }
.chips { display: grid; grid-template-columns: repeat(4, 1fr); gap: 16px; margin: 0 0 12px;
  padding: 0; list-style: none; }
.chip { padding: 12px 20px; background: var(--surface); border: 1px solid var(--rule);
  border-radius: var(--radius); color: var(--muted); font-size: 14px; }
.chip strong { display: block; color: var(--ink); font: 500 24px/32px var(--font-display);
  font-variant-numeric: tabular-nums; }
.chip.alert { border-color: var(--danger); }
.chip.alert strong { color: var(--danger); }
@media (max-width: 1100px) { .subtitle { display: none; } }
@media (max-width: 800px) {
  main { padding: 16px; }
  .topbar { padding: 0 16px; }
  .topbar h1 { flex-shrink: 1; max-width: 30%; }
  [role=tablist] { flex: 0 1 auto; }
  .region { grid-template-columns: 1fr; }
  .chips { grid-template-columns: repeat(2, 1fr); }
}
.path { font: 13px/20px var(--font-mono); }
.doc { display: block; color: var(--muted); font-size: 14px; line-height: 20px; }
.count { color: var(--muted); font-size: 14px; font-variant-numeric: tabular-nums; }
.tangled { margin: 0 0 12px; padding: 8px 16px; background: var(--danger-tint);
  border: 1px solid var(--danger); border-radius: var(--radius); overflow-wrap: anywhere; }
.scroll { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums; }
th, td { padding: 8px 12px; border-bottom: 1px solid var(--rule); text-align: left;
  vertical-align: top; font-size: 14px; line-height: 20px; }
td { overflow-wrap: anywhere; min-width: 64px; }
th { background: var(--paper-alt); color: var(--muted); font-weight: 500; white-space: nowrap; }
th.num, td.num { text-align: right; }
th:first-child, td:first-child { min-width: 240px; }
footer { max-width: 1488px; margin: 0 auto; padding: 0 24px 24px; color: var(--muted);
  font-size: 13px; }
"""

# Without script, everything is shown one below the other and the controls stay hidden.
_SCRIPT = """
(function () {
  var root = document.documentElement;
  var toggle = document.getElementById('theme-toggle');
  var system = window.matchMedia('(prefers-color-scheme: dark)');
  function next() {
    var theme = root.getAttribute('data-theme') || (system.matches ? 'dark' : 'light');
    return theme === 'dark' ? 'light' : 'dark';
  }
  function label() {
    toggle.textContent = next() === 'dark' ? 'Dark' : 'Light';
    toggle.setAttribute('aria-label', 'Switch to ' + next() + ' theme');
  }
  // Storage may be unavailable, as for some local files.
  try {
    var saved = localStorage.getItem('atlas-theme');
    if (saved === 'light' || saved === 'dark') { root.setAttribute('data-theme', saved); }
  } catch (error) {}
  toggle.addEventListener('click', function () {
    var theme = next();
    root.setAttribute('data-theme', theme);
    try { localStorage.setItem('atlas-theme', theme); } catch (error) {}
    label();
  });
  system.addEventListener('change', label);
  label();
  toggle.hidden = false;

  var tablist = document.querySelector('[role=tablist]');
  var tabs = Array.from(tablist.querySelectorAll('[role=tab]'));
  function select(chosen) {
    tabs.forEach(function (tab) {
      var active = tab === chosen;
      tab.setAttribute('aria-selected', String(active));
      tab.tabIndex = active ? 0 : -1;
      document.getElementById(tab.getAttribute('aria-controls')).hidden = !active;
    });
    chosen.scrollIntoView({ block: 'nearest', inline: 'nearest' });  // the bar may scroll
  }
  tabs.forEach(function (tab, index) {
    tab.addEventListener('click', function () { select(tab); });
    tab.addEventListener('keydown', function (event) {
      var step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
      if (!step) { return; }
      var other = tabs[(index + step + tabs.length) % tabs.length];
      select(other);
      other.focus();
    });
  });
  tablist.hidden = false;
  select(document.getElementById(tablist.getAttribute('data-start')));

  var areaSelect = document.getElementById('area-select');
  var regions = Array.from(document.querySelectorAll('[data-region]'));
  function showArea(name) {
    regions.forEach(function (region) {
      region.hidden = region.getAttribute('data-region') !== name;
    });
  }
  function openArea(name) {
    var tab = document.getElementById('tab-areas');
    var known = regions.some(function (region) {
      return region.getAttribute('data-region') === name;
    });
    if (!tab || !known) { return; }
    areaSelect.value = name;
    showArea(name);
    select(tab);
    tab.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  }
  if (areaSelect) {
    areaSelect.addEventListener('change', function () { showArea(areaSelect.value); });
    document.getElementById('area-controls').hidden = false;
    showArea(areaSelect.value);
  }
  document.addEventListener('click', function (event) {
    var link = event.target.closest('[data-area], [data-goto]');
    if (link) { openArea(link.getAttribute('data-area') || link.getAttribute('data-goto')); }
  });
  document.addEventListener('keydown', function (event) {
    var card = event.target.closest('[data-area]');
    if (card && (event.key === 'Enter' || event.key === ' ')) {
      event.preventDefault();
      openArea(card.getAttribute('data-area'));
    }
  });

  // The arrows that do not touch a box fade while it is pointed at or has the focus.
  document.querySelectorAll('.diagram-svg').forEach(function (drawing) {
    var arrows = Array.from(drawing.querySelectorAll('[data-from]'));
    function show(box) {
      var number = box && box.getAttribute('data-node');
      arrows.forEach(function (arrow) {
        arrow.classList.toggle('faded', Boolean(box)
          && arrow.getAttribute('data-from') !== number
          && arrow.getAttribute('data-to') !== number);
      });
    }
    function showFocused() {
      var active = document.activeElement;
      show(active && drawing.contains(active) ? active.closest('[data-node]') : null);
    }
    drawing.querySelectorAll('[data-node]').forEach(function (box) {
      if (!box.hasAttribute('href')) { box.setAttribute('tabindex', '0'); }
      box.addEventListener('pointerenter', function () { show(box); });
      box.addEventListener('pointerleave', showFocused);
      box.addEventListener('focus', function () { show(box); });
      box.addEventListener('blur', function () { show(null); });
    });
  });

  // A link to a detail chart also works from outside of its tab.
  function openChart() {
    var chart = /^#chart-[0-9]+$/.test(location.hash)
      && document.getElementById(location.hash.slice(1));
    if (chart) {
      select(document.getElementById('tab-route'));
      chart.scrollIntoView();
      chart.focus({ preventScroll: true });
    }
  }
  window.addEventListener('hashchange', openChart);
  openChart();

  var search = document.getElementById('index-search');
  if (search) {
    var others = document.getElementById('index-tests');
    var rows = Array.from(document.querySelectorAll('#index-table [data-search]'));
    var update = function () {
      var words = search.value.toLowerCase().split(/\\s+/);
      var shown = 0;
      rows.forEach(function (row) {
        var text = row.getAttribute('data-search').toLowerCase();
        row.hidden = (row.hasAttribute('data-test') && !others.checked)
          || !words.every(function (word) { return text.includes(word); });
        if (!row.hidden) { shown += 1; }
      });
      document.getElementById('index-count').textContent =
        shown + ' of ' + rows.length + ' files shown';
    };
    search.addEventListener('input', update);
    others.addEventListener('change', update);
    document.getElementById('index-controls').hidden = false;
    update();
  }
})();
"""


_NUMBER_CLASS = ' class="num"'


def _jump(area: str) -> str:
    """A link to ``area`` in the Areas tab."""
    return (
        f'<button type="button" class="jump" data-goto="{html.escape(area)}">'
        f"{escape_text(area)}</button>"
    )


def _path(path: str) -> str:
    return f'<span class="path">{escape_text(path)}</span>'


def html_table(
    headings: Sequence[str], rows: Iterable[str], numeric: Sequence[int] = (), attributes: str = ""
) -> str:
    """A table of ``rows``, see ``table_row``. The columns at ``numeric`` have numbers."""
    head = "".join(
        f'<th scope="col"{_NUMBER_CLASS if index in numeric else ""}>{html.escape(heading)}</th>'
        for index, heading in enumerate(headings)
    )
    return "\n".join(
        [
            f'<div class="scroll"><table{attributes}>',
            f"<thead><tr>{head}</tr></thead>",
            "<tbody>",
            *rows,
            "</tbody>",
            "</table></div>",
        ]
    )


def table_row(cells: Iterable[str], numeric: Sequence[int] = (), attributes: str = "") -> str:
    """A table row whose ``cells`` are HTML already."""
    return (
        f"<tr{attributes}>"
        + "".join(
            f"<td{_NUMBER_CLASS if index in numeric else ''}>{cell}</td>"
            for index, cell in enumerate(cells)
        )
        + "</tr>"
    )


def _stage(key: str, card: str) -> str:
    """A ``.canvas-card`` on a grid of dots."""
    # A pattern in a hidden tab may not be found from another one, so each has its own.
    return (
        f'<div class="stage"><svg class="dots" aria-hidden="true"><defs>'
        f'<pattern id="dots-{key}" width="20" height="20" patternUnits="userSpaceOnUse">'
        '<circle cx="10" cy="10" r="1"/></pattern></defs>'
        f'<rect width="100%" height="100%" fill="url(#dots-{key})"/></svg>\n{card}\n</div>'
    )


def _map_panel(system_map: SystemMap, hints: Mapping[str, str], facts: FactsSummary) -> str:
    pill = " · ".join(
        [
            counted(facts.areas, "area"),
            counted(facts.files, "file"),
            counted(facts.lines, "line"),
            counted(facts.tangles, "tangle"),
        ]
    )
    card = f'<div class="canvas-card">\n{render_map(system_map, hints, compact=True)}\n</div>'
    return f'<p class="facts" id="facts">{pill}</p>\n{_stage("map", card)}'


def _flow_panel(
    diagram: FlowchartDiagram,
    arch_spec: dict | None,
    origin: Origin,
    route: MainRouteView,
    audience: str,
) -> str:
    """The main chart and its notes, and below them each detail chart with its own."""
    paths = paths_of(diagram, arch_spec)
    details = numbered_details(diagram)
    card = _stage("route", render_flowchart_panel(diagram, paths, in_report=True))
    panel = f"{card}\n{notes_html(flowchart_notes(diagram, arch_spec, origin))}"
    if details:  # only then do the charts have numbers
        panel = (
            '<article id="chart-1" class="main-chart" tabindex="-1" aria-label="Main chart">\n'
            f"{panel}\n</article>"
        )
    if len(route.entrypoints) > 1 or (route.entrypoints and not route.selected):
        opened = " open" if audience == "maintainer" else ""
        listed = "".join(f"<li>{_path(name)}</li>" for name in route.entrypoints)
        panel += (
            f'\n<details class="card-box"{opened}><summary>All entrypoints '
            f"({len(route.entrypoints):,})</summary>\n<ul>{listed}</ul></details>"
        )
    for number, detail in details:
        title = chart_title(number, detail)
        drawing = render_flowchart_panel(
            detail.diagram, paths, details=details, name=title, in_report=True
        )
        notes = flowchart_notes(detail.diagram, arch_spec, origin, is_detail=True)
        panel += (
            f'\n<article class="chart" id="chart-{number}" tabindex="-1" '
            f'aria-labelledby="chart-{number}-title">\n'
            f'<h2 id="chart-{number}-title">{escape_text(title)}</h2>\n'
            f"{_stage(f'route-{number}', drawing)}\n{notes_html(notes)}\n</article>"
        )
    return panel


def with_hints(route: MainRouteView, hints: Mapping[str, str]) -> MainRouteView:
    """``route``, where automatic steps without a detail have the hint of their area.

    Not the first one, which shows the entrypoint instead.
    """
    if route.source != "automatic":
        return route
    return replace(
        route,
        steps=tuple(
            replace(step, detail=step.detail or hints.get(step.label, "")) if index else step
            for index, step in enumerate(route.steps)
        ),
    )


def _known_links[
    Item: (ArchNode, FlowNode, SwimlaneStep, SequenceActor, DataModelEntity, StateNode, LayerBand)
](
    items: Iterable[Item], areas: Iterable[str]
) -> tuple[Item, ...]:
    """``items`` without links to anything but ``areas``."""
    known = set(areas)
    return tuple(item if item.area in known else replace(item, area="") for item in items)


def _linked[Diagram: (ArchitectureDiagram, FlowchartDiagram)](
    diagram: Diagram, areas: Iterable[str]
) -> Diagram:
    """``diagram``, also its detail charts, without links to anything but ``areas``."""
    known = set(areas)
    if isinstance(diagram, FlowchartDiagram):
        details = tuple(
            replace(detail, diagram=_linked(detail.diagram, known)) for detail in diagram.details
        )
        diagram = replace(diagram, details=details)
    return replace(diagram, nodes=_known_links(diagram.nodes, known))


@dataclass(frozen=True)
class OptionalPanel:
    """A rendered diagram that a blueprint may have besides the architecture and the flow."""

    key: str  # of its tab, and the name of its figure
    heading: str
    panel: str  # HTML, with the legend and the note
    notes: DiagramNotes  # without the legend


def optional_panels(
    arch_spec: dict | None, origin: Origin, *, areas: Iterable[str] = (), in_report: bool = False
) -> list[OptionalPanel]:
    """The diagrams besides the architecture and the flow, as far as ``arch_spec`` has them.

    Only ``areas`` are linked. ``in_report`` adds what the script of the report needs. Raises
    ``ValueError`` if one of them is invalid.
    """
    if arch_spec is None:
        return []
    known = set(areas)
    found = []  # key, heading, panel and note
    if swimlane := build_swimlane_diagram(arch_spec):
        swimlane = replace(swimlane, steps=_known_links(swimlane.steps, known))
        panel = render_swimlane_panel(swimlane, in_report=in_report)
        found.append(("swimlane", "Swimlane", panel, swimlane.note))
    if sequence := build_sequence_diagram(arch_spec):
        sequence = replace(sequence, actors=_known_links(sequence.actors, known))
        panel = render_sequence_panel(sequence, in_report=in_report)
        found.append(("sequence", "Sequence", panel, sequence.note))
    if data_model := build_data_model_diagram(arch_spec):
        data_model = replace(data_model, entities=_known_links(data_model.entities, known))
        panel = render_data_model_panel(data_model, in_report=in_report)
        found.append(("data-model", "Data Model", panel, data_model.note))
    if db_schema := build_db_schema_diagram(arch_spec):
        panel = render_db_schema_panel(db_schema, in_report=in_report)
        found.append(("db-schema", "DB Schema", panel, db_schema.note))
    if machine := build_state_machine_diagram(arch_spec):
        machine = replace(machine, states=_known_links(machine.states, known))
        panel = render_state_machine_panel(machine, in_report=in_report)
        found.append(("state-machine", "State Machine", panel, machine.note))
    if service := build_service_blueprint_diagram(arch_spec):
        panel = render_service_blueprint_panel(service, in_report=in_report)
        found.append(("service-blueprint", "Service Blueprint", panel, service.note))
    if stack := build_layer_stack_diagram(arch_spec):
        stack = replace(stack, layers=_known_links(stack.layers, known))
        panel = render_layer_stack_panel(stack, in_report=in_report)
        found.append(("layers", "Layers", panel, stack.note))
    if not found:
        return []
    # Of a diagram, the line only needs the source, which is the blueprint for all of these.
    written = FlowchartDiagram((), (), source="blueprint")
    told = origin_line(written, notes_from_blueprint(arch_spec), origin)
    return [
        OptionalPanel(key, heading, panel, DiagramNotes((), note, (), told))
        for key, heading, panel, note in found
    ]


def _optional_tab(optional: OptionalPanel) -> tuple[str, str, str]:
    # The page has the shared rules already. Again, they would replace those of the panels
    # before this one, which are as specific.
    panel = optional.panel.replace(_BASE_CSS, "", 1)
    content = f"{_stage(optional.key, panel)}\n{notes_html(optional.notes)}"
    return optional.key, optional.heading, content


def _neighbours(areas: tuple[tuple[str, int], ...], empty: str) -> str:
    if not areas:
        return f'<p class="note">{empty}</p>'
    return (
        "<ul>"
        + "".join(
            f'<li>{_jump(name)} <span class="count">{counted(imports, "import")}</span></li>'
            for name, imports in areas
        )
        + "</ul>"
    )


def _region(area: AreaDetailView, hint: str) -> str:
    files = []
    for file in area.files:
        doc = (
            f'<span class="doc">{escape_text(file["doc"])}</span>'
            if clean_text(file["doc"])
            else ""
        )
        files.append(
            f"<li>{_path(file['path'])} "
            f'<span class="count">{counted(file["lines"], "line")}</span>{doc}</li>'
        )
    about = escape_text(area.role or hint)

    def card(title: str, content: str) -> str:
        return f'<div class="card-box"><h3>{title}</h3>{content}</div>'

    return "\n".join(
        [
            f'<article data-region="{html.escape(area.name)}">',
            f"<h2>{escape_text(area.name)}</h2>",
            *([f'<p class="about">{about}</p>'] if about else []),
            f'<span class="count">{counted(area.file_count, "file")} · '
            f'{counted(area.line_count, "line")}</span>',
            '<div class="region">',
            card("Who uses it", _neighbours(area.callers, "No other area imports it.")),
            card("Files", f"<ul>{''.join(files)}</ul>"),
            card("What it needs", _neighbours(area.dependencies, "It imports no other area.")),
            "</div>",
            "</article>",
        ]
    )


def _areas_panel(
    areas: tuple[AreaDetailView, ...], hints: Mapping[str, str], chosen: str | None
) -> str:
    if not areas:
        return '<p class="card-box">There are no areas to show.</p>'
    options = "".join(
        f'<option value="{html.escape(area.name)}"{" selected" if area.name == chosen else ""}>'
        f"{escape_text(area.name)}</option>"
        for area in areas
    )
    return "\n".join(
        [
            '<p class="controls" id="area-controls" hidden><label for="area-select">Area</label>'
            f'<select id="area-select" autocomplete="off">{options}</select></p>',
            *(_region(area, hints.get(area.name, "")) for area in areas),
        ]
    )


def _health_panel(health: HealthView, scope: str, left_out: int, *, linked: bool) -> str:
    """The health of the code. Names of areas lead to them if ``linked``."""
    area_link = _jump if linked else escape_text

    def section(title: str, count: int, about: str, content: str, empty: str) -> str:
        shown = (
            f'<p class="note">{about}</p>\n{content}' if count else (f'<p class="note">{empty}</p>')
        )
        return f'<section class="card-box">\n<h2>{title} ({count:,})</h2>\n{shown}\n</section>'

    def files(entries: tuple[dict, ...]) -> str:
        return html_table(
            ("File", "Area", "Lines"),
            (
                table_row(
                    (_path(entry["path"]), area_link(entry["area"]), f"{entry['lines']:,}"), (2,)
                )
                for entry in entries
            ),
            (2,),
        )

    tangles = []
    if health.area_tangles:
        tangles.append("<h3>Between areas</h3>")
        tangles += [
            f'<p class="tangled">{", ".join(map(area_link, tangle))}</p>'
            for tangle in health.area_tangles
        ]
    if health.file_cycles:
        tangles.append("<h3>Between files</h3>")
        tangles += [
            f'<p class="tangled">{", ".join(map(_path, cycle))}</p>' for cycle in health.file_cycles
        ]
    tangle_count = len(health.area_tangles) + len(health.file_cycles)
    # Tangles and unreadable files are problems; the others are only worth a look.
    chips = "".join(
        f'<li class="chip{" alert" if count and problem else ""}">'
        f"<strong>{count:,}</strong>{label}</li>"
        for label, count, problem in (
            ("Tangles", tangle_count, True),
            ("Unreadable", len(health.unreadable), True),
            ("Large files", len(health.large_files), False),
            ("Apparently unused", len(health.apparently_unused), False),
        )
    )
    about = f"scope: {escape_text(scope)}"
    if scope == "full-repo" and left_out:
        about += f" · {counted(left_out, 'more file')} outside the map"
    return "\n".join(
        [
            f'<ul class="chips" aria-label="Summary">{chips}</ul>',
            f'<p class="note" id="scope">Checked {about}</p>',
            section(
                "Tangles",
                tangle_count,
                "Each box holds parts that depend on each other, so a change to one can "
                "break the others.",
                "\n".join(tangles),
                "No areas or files depend on each other in a circle.",
            ),
            section(
                "Unreadable files",
                len(health.unreadable),
                "These could not be parsed, so what they import and call is missing here.",
                html_table(
                    ("File", "Error"),
                    (
                        table_row((_path(entry["path"]), escape_text(entry["error"])))
                        for entry in health.unreadable
                    ),
                ),
                "No unreadable files in this scope.",
            ),
            section(
                "Large files",
                len(health.large_files),
                "Long files take more time to understand and to change safely.",
                files(health.large_files),
                "No file is unusually long.",
            ),
            section(
                "Apparently unused",
                len(health.apparently_unused),
                escape_text(health.unused_note),
                files(health.apparently_unused),
                "Every file is imported somewhere or starts something.",
            ),
        ]
    )


def _index_panel(index: tuple[IndexRow, ...], scope: str, audience: str) -> str:
    full = audience == "maintainer"

    def modules(names: tuple[str, ...]) -> str:
        if not full or not names:
            return f"{len(names):,}"
        return f"{len(names):,}: {', '.join(map(_path, names))}"

    # For a maintainer, the last two columns also have names.
    numeric = (2,) if full else (2, 3, 4)
    rows = []
    for row in index:
        doc = f'<span class="doc">{escape_text(row.doc)}</span>' if clean_text(row.doc) else ""
        name = f'<span class="doc">{escape_text(row.name)}</span>' if full else ""
        cells = (
            _path(row.path) + name + doc,
            _jump(row.area) if row.area else "–",
            f"{row.lines:,}",
            modules(row.imports),
            modules(row.imported_by),
        )
        words = escape_text(f"{row.path} {row.name} {row.area} {row.doc}")
        test = " data-test" if row.is_test_or_doc else ""
        rows.append(table_row(cells, numeric, f' data-search="{words}"{test}'))
    checked = " checked" if scope == "full-repo" else ""
    return "\n".join(
        [
            '<div class="card-box">',
            '<div class="controls" id="index-controls" hidden>',
            '<input type="search" id="index-search" aria-label="Search files" autocomplete="off" '
            'placeholder="Search path, area or description">',
            '<label><input type="checkbox" id="index-tests" autocomplete="off"'
            f"{checked}> Include tests &amp; docs</label>",
            '<span class="count" id="index-count" role="status"></span>',
            "</div>",
            html_table(
                ("File", "Area", "Lines", "Imports", "Imported by"),
                rows,
                numeric,
                ' id="index-table"',
            ),
            "</div>",
        ]
    )


# A small diagram: two parts that lead to a third.
_MARK = (
    '<svg class="mark" width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">'
    '<rect x="1.5" y="2.5" width="6" height="5"/>'
    '<rect x="1.5" y="12.5" width="6" height="5"/>'
    '<path d="M7.5 5H11V15H7.5M11 10H14"/><rect class="dot" x="14" y="7.5" width="5" '
    'height="5"/></svg>'
)
_DEFAULT_LABELS = frozenset(preset.brand.label for preset in BUILTIN_PRESETS.values())
_SOURCE_FOLDERS = {"src", "lib", "source", "python"}  # these name no project


def _project_title(graph: RepoGraph, profile: DesignProfile, system_map: SystemMap) -> str:
    """What people call the project, from the most deliberate source that has a name."""
    label = clean_text(profile.brand.label)
    folder = clean_text(PurePosixPath(graph.repo_root).name)
    title = clean_text(system_map.title)
    return (
        ("" if label in _DEFAULT_LABELS else label)
        or _pyproject_name(graph.repo_root)
        or ("" if title.lower() in _SOURCE_FOLDERS else title)
        or folder
        or title
        or "Repository"
    )


def _pyproject_name(repo_root: str) -> str:
    """The name in the ``pyproject.toml`` of a repository, or "" if it cannot be read."""
    name = pyproject_of(repo_root).get("name")
    return clean_text(name) if isinstance(name, str) else ""


def html_page(
    title: str,
    profile: DesignProfile,
    main: str,
    *,
    header: str = "",
    css: str = "",
    script: str = "",
) -> str:
    """A whole page in the design of ``profile``. All but ``css`` is HTML already.

    ``header`` comes after the title in the bar at the top, and ``css`` after the style
    sheet of the reports.
    """
    footer = (
        f"<footer>{escape_text(profile.brand.footer)}</footer>\n"
        if profile.brand.footer.strip()
        else ""
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
{render_tokens_css(profile)}{_CSS}{css}</style>
</head>
<body>
<header class="topbar">
{_MARK}
<h1 title="{title}">{title}</h1>
{header}</header>
<main>
{main}
</main>
{footer}{script}</body>
</html>
"""


def render_html(
    graph: RepoGraph,
    *,
    profile: DesignProfile | None = None,
    system_map: SystemMap | None = None,
    brief: AtlasBrief | None = None,
    views: AtlasViews | None = None,
    arch_spec: dict | None = None,
    origin: Origin | None = None,
) -> str:
    """A single-file viewer with a tab for each question of a reader.

    ``profile`` sets its design; the default is the default preset. ``system_map`` is
    the map of ``graph``; the default is the one without an areas or a story file.
    ``brief`` says who it is for: an executive gets only the architecture, the flow and
    the health, and a maintainer gets every name. If its scope is an area and there is a
    tab for areas, the viewer opens there. ``views`` are what the tabs say; the default is
    worked out from the rest. ``arch_spec`` is a blueprint, see ``load_arch_spec``; without
    one, the diagrams follow from the graph. Each optional diagram in it has a tab after the
    flow. Raises ``ValueError`` if it is invalid.
    ``origin`` tells what was checked and the commit; without it, the report claims neither.
    """
    if profile is None:
        profile = load_profile()
    if brief is None:
        brief = AtlasBrief()
    if system_map is None:
        system_map = build_map(graph)
    if views is None:
        views = build_atlas_views(graph, system_map, brief=brief)
    hints = docstring_hints(system_map, views.areas)
    executive = brief.audience == "executive"
    names = {area.name for area in views.areas}
    chosen = scoped_area(brief)
    if executive or chosen not in names:
        chosen = None

    # Without the tab of the areas, nothing leads to them.
    links = () if executive else names
    architecture = build_architecture_diagram(graph, system_map, arch_spec=arch_spec)
    flow = build_flowchart(with_hints(views.main_route, hints), arch_spec=arch_spec)
    origin = Origin() if origin is None else origin
    about_architecture = architecture_notes(architecture, system_map, arch_spec, origin)
    drawing = render_architecture_panel(
        _linked(architecture, links), paths_of(architecture, arch_spec), in_report=True
    )
    card = _stage("arch", drawing)
    overview = [
        ("arch", "Architecture", f"{card}\n{notes_html(about_architecture)}"),
        (
            "route",
            "Flow",
            _flow_panel(_linked(flow, links), arch_spec, origin, views.main_route, brief.audience),
        ),
        *map(_optional_tab, optional_panels(arch_spec, origin, areas=links, in_report=True)),
    ]
    health = (
        "health",
        "Health",
        _health_panel(views.health, brief.scope, system_map.left_out_files, linked=not executive),
    )
    details = (
        [health]
        if executive
        else [
            ("map", "Code Map", _map_panel(system_map, hints, views.facts)),
            ("areas", "Areas", _areas_panel(views.areas, hints, chosen)),
            health,
            ("index", "Index", _index_panel(views.index, brief.scope, brief.audience)),
        ]
    )
    start = "areas" if chosen else "arch"

    def tabs(group: list[tuple[str, str, str]]) -> str:
        return "\n".join(
            f'<button type="button" role="tab" id="tab-{key}" aria-controls="panel-{key}" '
            f'aria-selected="{"true" if key == start else "false"}">{heading}</button>'
            for key, heading, _ in group
        )

    sections = "\n".join(
        f'<section role="tabpanel" id="panel-{key}" aria-labelledby="tab-{key}">\n'
        f"{content}\n</section>"
        for key, _, content in overview + details
    )
    title = escape_text(_project_title(graph, profile, system_map))
    about = escape_text(profile.brand.subtitle) or escape_text(system_map.sentence)
    subtitle = f'<p class="subtitle" title="{about}">{about}</p>\n' if about else ""
    header = f"""{subtitle}<div role="tablist" aria-label="Views" data-start="tab-{start}" hidden>
{tabs(overview)}
<span class="tab-gap" role="presentation"></span>
{tabs(details)}
</div>
<button type="button" class="theme-toggle" id="theme-toggle" hidden>Theme</button>
"""
    return html_page(
        title, profile, sections, header=header, script=f"<script>{_SCRIPT}</script>\n"
    )
