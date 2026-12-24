"""Render a :class:`RepoGraph` as Mermaid diagrams, Markdown and HTML.

The HTML report has six tabs, each of which answers one question of a reader. Their
content comes from ``arch_view``, ``flow_view``, ``system_map`` and ``views``; this module
only writes it down. The report is one file without third-party code or network access, and
its colors and fonts come from a :class:`DesignProfile`. The Mermaid sources carry no
design profile styling.

``build_atlas`` goes all the way from a repository to its reports, in memory.

Every name, path and label comes from the analyzed repository and is therefore
untrusted: it is escaped for whichever format it is written into.
"""

from __future__ import annotations

import html
import json
import os
import re
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

from repo_atlas.analyzer import _cycles, analyze_repo
from repo_atlas.arch_view import (
    ArchitectureDiagram,
    build_architecture_diagram,
    load_arch_spec,
    render_architecture_panel,
)
from repo_atlas.brief import AtlasBrief, load_brief
from repo_atlas.design import (
    BUILTIN_PRESETS,
    PROFILE_FILENAME,
    DesignProfile,
    _resolve_local,
    load_profile,
    render_tokens_css,
)
from repo_atlas.flow_view import FlowchartDiagram, build_flowchart, render_flowchart_panel
from repo_atlas.map_view import _clean, docstring_hints, render_map
from repo_atlas.models import RepoGraph
from repo_atlas.session import _MAIN_ROUTE, AtlasSession, SessionOverrides, _story
from repo_atlas.system_map import (
    STORY_FILENAME,
    Band,
    SystemMap,
    _automatic_scope,
    _is_link,
    _list,
    _matches,
    _named_scope,
    _object,
    build_map,
    load_map_files,
)
from repo_atlas.views import (
    AreaDetailView,
    AtlasViews,
    FactsSummary,
    HealthView,
    IndexRow,
    MainRouteView,
    build_atlas_views,
)

_LAYERS = ("entrypoint", "controller", "service", "model", "storage", "other")
_CYCLE_STYLE = "fill:#fde2e2,stroke:#c0392b,stroke-width:2px,color:#611"
# Characters Mermaid could read as syntax, markup, directives or math.
_MERMAID_SPECIAL = frozenset('"#&<>`%$\\')
_MERMAID_NAMED = {'"': "#quot;", "<": "#lt;", ">": "#gt;"}

_DIAGRAM_NOTES = {
    "flow": "Arrows follow the order in which calls are first reached from each "
    "entrypoint; they do not always mean a direct call.",
    "dependencies": "An arrow points from a module to a module it imports. "
    "Thick red arrows and red nodes belong to an import cycle.",
}


# -- Mermaid ---------------------------------------------------------------


def _label(text: str) -> str:
    """A quoted Mermaid label showing ``text`` literally."""
    text = _clean(text)
    special = _MERMAID_SPECIAL
    # Mermaid's preprocessor mangles entities after a colon on "style" lines.
    if "style" in text or "classDef" in text:
        special = special | {":"}
    escaped = "".join(_MERMAID_NAMED.get(c, f"#{ord(c)};") if c in special else c for c in text)
    return f'"{escaped or " "}"'


def _ids(prefix: str, names: Iterable) -> dict:
    """Map each name to a distinct node ID made of ``[A-Za-z0-9_]``.

    The prefix keeps IDs clear of Mermaid keywords such as ``end``.
    """
    result: dict = {}
    used: set[str] = set()
    for name in sorted(set(names)):
        text = "_".join(name) if isinstance(name, tuple) else name
        base = f"{prefix}_{re.sub(r'[^A-Za-z0-9_]', '_', text)}"
        candidate, number = base, 1
        while candidate in used:
            number += 1
            candidate = f"{base}_{number}"
        used.add(candidate)
        result[name] = candidate
    return result


# -- Diagram contents ------------------------------------------------------


def _architecture(graph: RepoGraph) -> tuple[list, list[tuple[str, str]]]:
    """Packages as ``(id, title, [(layer_id, layer, [(node_id, name)])])``, and
    the import edges between layer IDs.
    """
    groups: dict[str, dict[str, list[str]]] = {}
    for module in sorted(graph.modules):
        layers = groups.setdefault(module.package, {})
        layers.setdefault(module.layer, []).append(module.name)

    node_ids = _ids("m", (m.name for m in graph.modules))
    package_ids = _ids("p", groups)
    layer_ids = _ids("l", ((p, layer) for p, layers in groups.items() for layer in layers))
    order = {layer: index for index, layer in enumerate(_LAYERS)}
    packages = [
        (
            package_ids[package],
            package or "(top level)",
            [
                (
                    layer_ids[package, layer],
                    layer,
                    [(node_ids[name], name) for name in groups[package][layer]],
                )
                for layer in sorted(groups[package], key=lambda n: (order.get(n, len(order)), n))
            ],
        )
        for package in sorted(groups)
    ]

    group_of = {m.name: layer_ids[m.package, m.layer] for m in graph.modules}
    edges = {
        (group_of[d.source], group_of[d.target])
        for d in graph.dependencies
        if d.source in group_of and d.target in group_of
    }
    return packages, sorted((s, t) for s, t in edges if s != t)


def _chains(graph: RepoGraph) -> list[list[tuple[str, str]]]:
    """``(node_id, label)`` chains, one per flow: its label, then its steps."""
    # Flows never share nodes: merging them would suggest paths that do not exist.
    return [
        [(f"f{index}", flow.label)]
        + [
            (f"f{index}_{number}", step)
            for number, step in enumerate(flow.steps or (flow.entrypoint,))
        ]
        for index, flow in enumerate(sorted(graph.flows))
    ]


def _imports(graph: RepoGraph) -> tuple[dict[str, str], list, set[str]]:
    """Node IDs by module name, ``(source, target, cyclic)`` edges, cycle members."""
    edges = sorted({(d.source, d.target) for d in graph.dependencies})
    names = {m.name for m in graph.modules}
    names.update(name for edge in edges for name in edge)
    component = {name: index for index, cycle in enumerate(graph.cycles) for name in cycle}
    marked = [(s, t, s in component and component[s] == component.get(t)) for s, t in edges]
    node_ids = _ids("m", names)
    return node_ids, marked, set(component) & names


_NO_MODULES = "No Python modules found"
_NO_FLOWS = "No routes or CLI entrypoints detected"


def render_architecture_mermaid(graph: RepoGraph) -> str:
    """Modules grouped by package and layer, with the imports between groups."""
    lines = ["flowchart TD"]
    if not graph.modules:
        return "\n".join([*lines, f'    empty["{_NO_MODULES}"]'])

    packages, edges = _architecture(graph)
    for package_id, title, layers in packages:
        lines.append(f"    subgraph {package_id}[{_label(title)}]")
        for layer_id, layer, modules in layers:
            lines.append(f"        subgraph {layer_id}[{_label(layer)}]")
            lines.extend(f"            {node}[{_label(name)}]" for node, name in modules)
            lines.append("        end")
        lines.append("    end")
    lines.extend(f"    {source} --> {target}" for source, target in edges)
    return "\n".join(lines)


def render_flow_mermaid(graph: RepoGraph) -> str:
    """One left-to-right chain for every HTTP route and CLI entrypoint."""
    lines = ["flowchart LR"]
    if not graph.flows:
        return "\n".join([*lines, f'    empty["{_NO_FLOWS}"]'])

    for (start, label), *steps in _chains(graph):
        lines.append(f"    {start}([{_label(label)}])")
        previous = start
        for node, step in steps:
            lines.append(f"    {node}[{_label(step)}]")
            lines.append(f"    {previous} --> {node}")
            previous = node
    return "\n".join(lines)


def render_dependency_mermaid(graph: RepoGraph) -> str:
    """Module imports, with the members and edges of cycles highlighted."""
    lines = ["flowchart LR"]
    node_ids, edges, members = _imports(graph)
    if not node_ids:
        return "\n".join([*lines, f'    empty["{_NO_MODULES}"]'])

    lines.extend(f"    {node}[{_label(name)}]" for name, node in node_ids.items())
    cyclic_edges: list[str] = []
    for index, (source, target, cyclic) in enumerate(edges):
        arrow = "==>|cycle|" if cyclic else "-->"
        lines.append(f"    {node_ids[source]} {arrow} {node_ids[target]}")
        if cyclic:
            cyclic_edges.append(str(index))  # linkStyle counts edges in order

    if members:
        lines.append(f"    classDef cycle {_CYCLE_STYLE}")
        lines.append(f"    class {','.join(node_ids[n] for n in sorted(members))} cycle")
    if cyclic_edges:
        lines.append(f"    linkStyle {','.join(cyclic_edges)} stroke:#c0392b,stroke-width:3px")
    return "\n".join(lines)


def _diagrams(graph: RepoGraph) -> list[tuple[str, str, str]]:
    return [
        ("architecture", "Architecture", render_architecture_mermaid(graph)),
        ("flow", "Request Flow", render_flow_mermaid(graph)),
        ("dependencies", "Module Dependencies", render_dependency_mermaid(graph)),
    ]


def _metrics(graph: RepoGraph) -> list[tuple[str, int]]:
    return [
        ("modules", len(graph.modules)),
        ("deps", len(graph.dependencies)),
        ("cycles", len(graph.cycles)),
        ("entrypoints", len(graph.flows)),
        ("parse_errors", len(graph.parse_errors)),
    ]


def _title(graph: RepoGraph) -> str:
    name = PurePosixPath(graph.repo_root).name or graph.repo_root
    return f"Repo Atlas: {_clean(name)}"


# -- Markdown --------------------------------------------------------------


def _md(text: str) -> str:
    """``text`` as literal inline Markdown, including inside raw-HTML renderers."""
    return re.sub(r"([\\`*_\[\]|~])", r"\\\1", html.escape(_clean(text), quote=False))


def render_markdown(graph: RepoGraph) -> str:
    """A report with summary metrics and the three diagrams."""
    lines = [
        f"# {_md(_title(graph))}",
        "",
        "## Summary",
        "",
        "| Metric | Count |",
        "| --- | ---: |",
    ]
    lines.extend(f"| {name} | {count} |" for name, count in _metrics(graph))
    for key, heading, source in _diagrams(graph):
        lines.extend(["", f"## {heading}", ""])
        if key in _DIAGRAM_NOTES:
            lines.extend([_DIAGRAM_NOTES[key], ""])
        lines.extend(["```mermaid", source, "```"])
    if graph.cycles:
        lines.extend(["", "## Cycles", ""])
        lines.extend(f"- {', '.join(map(_md, cycle))}" for cycle in graph.cycles)
    if graph.parse_errors:
        lines.extend(["", "## Parse errors", ""])
        lines.extend(f"- {_md(e.path)}: {_md(e.error)}" for e in graph.parse_errors)
    return "\n".join(lines) + "\n"


# -- HTML ------------------------------------------------------------------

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
    var saved = localStorage.getItem('repo-atlas-theme');
    if (saved === 'light' || saved === 'dark') { root.setAttribute('data-theme', saved); }
  } catch (error) {}
  toggle.addEventListener('click', function () {
    var theme = next();
    root.setAttribute('data-theme', theme);
    try { localStorage.setItem('repo-atlas-theme', theme); } catch (error) {}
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


def _esc(text: str) -> str:
    return html.escape(_clean(text))


def _count(number: int, noun: str) -> str:
    return f"{number:,} {noun}" + ("" if number == 1 else "s")


def _jump(area: str) -> str:
    """A link to ``area`` in the Areas tab."""
    return (
        f'<button type="button" class="jump" data-goto="{html.escape(area)}">'
        f"{_esc(area)}</button>"
    )


def _path(path: str) -> str:
    return f'<span class="path">{_esc(path)}</span>'


def _table(
    headings: Sequence[str], rows: Iterable[str], numeric: Sequence[int] = (), attributes: str = ""
) -> str:
    """A table of ``rows``, see ``_row``. The columns at ``numeric`` have numbers."""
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


def _row(cells: Iterable[str], numeric: Sequence[int] = (), attributes: str = "") -> str:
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
            _count(facts.areas, "area"),
            _count(facts.files, "file"),
            _count(facts.lines, "line"),
            _count(facts.tangles, "tangle"),
        ]
    )
    card = f'<div class="canvas-card">\n{render_map(system_map, hints, compact=True)}\n</div>'
    return f'<p class="facts" id="facts">{pill}</p>\n{_stage("map", card)}'


def _flow_panel(diagram: FlowchartDiagram, route: MainRouteView, audience: str) -> str:
    panel = _stage("route", render_flowchart_panel(diagram))
    if len(route.entrypoints) > 1 or (route.entrypoints and not route.selected):
        opened = " open" if audience == "maintainer" else ""
        listed = "".join(f"<li>{_path(name)}</li>" for name in route.entrypoints)
        panel += (
            f'\n<details class="card-box"{opened}><summary>All entrypoints '
            f"({len(route.entrypoints):,})</summary>\n<ul>{listed}</ul></details>"
        )
    return panel


def _with_hints(route: MainRouteView, hints: Mapping[str, str]) -> MainRouteView:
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


def _linked[Diagram: (ArchitectureDiagram, FlowchartDiagram)](
    diagram: Diagram, areas: Iterable[str]
) -> Diagram:
    """``diagram`` without links to anything but ``areas``."""
    known = set(areas)
    return replace(
        diagram,
        nodes=tuple(
            node if node.area in known else replace(node, area="") for node in diagram.nodes
        ),
    )


def _neighbours(areas: tuple[tuple[str, int], ...], empty: str) -> str:
    if not areas:
        return f'<p class="note">{empty}</p>'
    return (
        "<ul>"
        + "".join(
            f'<li>{_jump(name)} <span class="count">{_count(imports, "import")}</span></li>'
            for name, imports in areas
        )
        + "</ul>"
    )


def _region(area: AreaDetailView, hint: str) -> str:
    files = []
    for file in area.files:
        doc = f'<span class="doc">{_esc(file["doc"])}</span>' if _clean(file["doc"]) else ""
        files.append(
            f"<li>{_path(file['path'])} "
            f'<span class="count">{_count(file["lines"], "line")}</span>{doc}</li>'
        )
    about = _esc(area.role or hint)

    def card(title: str, content: str) -> str:
        return f'<div class="card-box"><h3>{title}</h3>{content}</div>'

    return "\n".join(
        [
            f'<article data-region="{html.escape(area.name)}">',
            f"<h2>{_esc(area.name)}</h2>",
            *([f'<p class="about">{about}</p>'] if about else []),
            f'<span class="count">{_count(area.file_count, "file")} · '
            f'{_count(area.line_count, "line")}</span>',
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
        f"{_esc(area.name)}</option>"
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
    area_link = _jump if linked else _esc

    def section(title: str, count: int, about: str, content: str, empty: str) -> str:
        shown = (
            f'<p class="note">{about}</p>\n{content}' if count else (f'<p class="note">{empty}</p>')
        )
        return f'<section class="card-box">\n<h2>{title} ({count:,})</h2>\n{shown}\n</section>'

    def files(entries: tuple[dict, ...]) -> str:
        return _table(
            ("File", "Area", "Lines"),
            (
                _row((_path(entry["path"]), area_link(entry["area"]), f"{entry['lines']:,}"), (2,))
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
    about = f"scope: {_esc(scope)}"
    if scope == "full-repo" and left_out:
        about += f" · {_count(left_out, 'more file')} outside the map"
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
                _table(
                    ("File", "Error"),
                    (
                        _row((_path(entry["path"]), _esc(entry["error"])))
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
                _esc(health.unused_note),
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
        doc = f'<span class="doc">{_esc(row.doc)}</span>' if _clean(row.doc) else ""
        name = f'<span class="doc">{_esc(row.name)}</span>' if full else ""
        cells = (
            _path(row.path) + name + doc,
            _jump(row.area) if row.area else "–",
            f"{row.lines:,}",
            modules(row.imports),
            modules(row.imported_by),
        )
        words = _esc(f"{row.path} {row.name} {row.area} {row.doc}")
        test = " data-test" if row.is_test_or_doc else ""
        rows.append(_row(cells, numeric, f' data-search="{words}"{test}'))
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
            _table(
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
_MAX_PYPROJECT_BYTES = 256 * 1024


def _project_title(graph: RepoGraph, profile: DesignProfile, system_map: SystemMap) -> str:
    """What people call the project, from the most deliberate source that has a name."""
    label = _clean(profile.brand.label)
    folder = _clean(PurePosixPath(graph.repo_root).name)
    title = _clean(system_map.title)
    return (
        ("" if label in _DEFAULT_LABELS else label)
        or _pyproject_name(graph.repo_root)
        or ("" if title.lower() in _SOURCE_FOLDERS else title)
        or folder
        or title
        or "Repository"
    )


def _pyproject_project(repo_root: str | Path) -> dict:
    """The ``[project]`` table of ``pyproject.toml``, or ``{}`` if missing or unreadable."""
    try:
        # As for the other files of a repository, links are not followed out of it.
        path = _resolve_local(Path(repo_root)) / "pyproject.toml"
        if _is_link(path) or not path.is_file():
            return {}
        with path.open("rb") as file:
            content = file.read(_MAX_PYPROJECT_BYTES + 1)
        if len(content) > _MAX_PYPROJECT_BYTES:
            return {}
        project = tomllib.loads(content.decode("utf-8-sig")).get("project")
    except (OSError, ValueError, RecursionError):
        return {}
    return project if isinstance(project, dict) else {}


def _pyproject_name(repo_root: str) -> str:
    """The name in the ``pyproject.toml`` of a repository, or "" if it cannot be read."""
    name = _pyproject_project(repo_root).get("name")
    return _clean(name) if isinstance(name, str) else ""


def render_html(
    graph: RepoGraph,
    *,
    profile: DesignProfile | None = None,
    system_map: SystemMap | None = None,
    brief: AtlasBrief | None = None,
    views: AtlasViews | None = None,
    arch_spec: dict | None = None,
) -> str:
    """A single-file viewer with a tab for each question of a reader.

    ``profile`` sets its design; the default is the default preset. ``system_map`` is
    the map of ``graph``; the default is the one without an areas or a story file.
    ``brief`` says who it is for: an executive gets only the architecture, the flow and
    the health, and a maintainer gets every name. If its scope is an area and there is a
    tab for areas, the viewer opens there. ``views`` are what the tabs say; the default is
    worked out from the rest. ``arch_spec`` is a blueprint, see ``load_arch_spec``; without
    one, the diagrams follow from the graph. Raises ``ValueError`` if it is invalid.
    """
    if profile is None:
        profile = load_profile()
    if brief is None:
        brief = AtlasBrief()
    if system_map is None:
        system_map = build_map(graph)
    if views is None:
        views = build_atlas_views(graph, system_map, brief=brief)
    hints = docstring_hints(system_map, {area.name: area.files for area in views.areas})
    executive = brief.audience == "executive"
    names = {area.name for area in views.areas}
    chosen = _scoped_area(brief)
    if executive or chosen not in names:
        chosen = None

    # Without the tab of the areas, nothing leads to them.
    links = () if executive else names
    architecture = _linked(
        build_architecture_diagram(graph, system_map, arch_spec=arch_spec), links
    )
    flow = _linked(
        build_flowchart(_with_hints(views.main_route, hints), arch_spec=arch_spec), links
    )
    overview = [
        ("arch", "Architecture", _stage("arch", render_architecture_panel(architecture))),
        ("route", "Flow", _flow_panel(flow, views.main_route, brief.audience)),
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
    title = _esc(_project_title(graph, profile, system_map))
    about = _esc(profile.brand.subtitle) or _esc(system_map.sentence)
    subtitle = f'<p class="subtitle" title="{about}">{about}</p>\n' if about else ""
    footer = (
        f"<footer>{_esc(profile.brand.footer)}</footer>\n" if profile.brand.footer.strip() else ""
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
{render_tokens_css(profile)}{_CSS}</style>
</head>
<body>
<header class="topbar">
{_MARK}
<h1 title="{title}">{title}</h1>
{subtitle}<div role="tablist" aria-label="Views" data-start="tab-{start}" hidden>
{tabs(overview)}
<span class="tab-gap" role="presentation"></span>
{tabs(details)}
</div>
<button type="button" class="theme-toggle" id="theme-toggle" hidden>Theme</button>
</header>
<main>
{sections}
</main>
{footer}<script>{_SCRIPT}</script>
</body>
</html>
"""


# -- The whole atlas -------------------------------------------------------

_AREA_PREFIX = "area:"


@dataclass(frozen=True)
class AtlasContent:
    """What all reports and figures of a repository are made from."""

    graph: RepoGraph
    system_map: SystemMap
    brief: AtlasBrief
    views: AtlasViews
    arch_spec: dict | None


def build_atlas(
    repo_root: Path,
    *,
    brief: AtlasBrief | None = None,
    profile: DesignProfile | None = None,
    max_depth: int = 4,
    detail: str = "overview",
    expand: Sequence[str] = (),
    session: AtlasSession | None = None,
    arch_spec: dict | None = None,
) -> dict[str, str]:
    """Analyze a repository and return its ``graph.json``, ``report.md`` and ``report.html``.

    Nothing is written. The brief is ``brief``, else that of ``session``, else the
    repository's own. The design is ``profile``, else the one that the brief names, else
    the repository's own. The overrides of ``session`` apply to all reports: excluded
    paths are left out as if they did not exist. The architecture and the flow show the
    blueprint ``arch_spec``, which has the format of ``.atlas-arch.json``, else the one in
    the repository's file of that name, which is not read otherwise. An area may be called
    by its own name or by the one that the session gives it. Raises ``ValueError`` for
    invalid settings and ``OSError`` if the repository cannot be read.
    """
    repo = Path(repo_root)
    if brief is None:
        brief = load_brief(repo_root=repo) if session is None else session.brief
    if profile is None:
        profile = atlas_profile(repo, brief)
    content = load_content(
        repo,
        brief=brief,
        max_depth=max_depth,
        detail=detail,
        expand=expand,
        session=session,
        arch_spec=arch_spec,
    )
    return render_reports(content, profile)


def render_reports(content: AtlasContent, profile: DesignProfile) -> dict[str, str]:
    """The files of ``build_atlas`` for ``content``."""
    return {
        "graph.json": json.dumps(content.graph.to_dict(), indent=2) + "\n",
        "report.md": render_markdown(content.graph),
        "report.html": render_html(
            content.graph,
            profile=profile,
            system_map=content.system_map,
            brief=content.brief,
            views=content.views,
            arch_spec=content.arch_spec,
        ),
    }


def export_figures(
    content: AtlasContent,
    profile: DesignProfile,
    *,
    theme: str = "light",
    png: bool = True,
    image_format: str = "png",
    browser: Path | None = None,
    find_browser=None,
    export_fn=None,
) -> tuple[dict[str, bytes], str | None]:
    """Export static SVG (and optionally PNG or JPEG) figures for ``content``.

    Returns ``(artifacts, notice)`` where ``notice`` is set when raster export fell back
    to SVG only.
    """
    from repo_atlas.export import ExportError, export_static_artifacts, find_headless_browser

    exporter = export_fn or export_static_artifacts

    def export(*formats: str, chosen: Path | None = None) -> dict[str, bytes]:
        return exporter(
            content.graph,
            content.system_map,
            profile=profile,
            brief=content.brief,
            arch_spec=content.arch_spec,
            views=content.views,
            theme=theme,
            formats=formats,
            browser=chosen,
        )

    if not png:
        return export("svg"), None
    resolved = browser if browser is not None else (find_browser or find_headless_browser)()
    if resolved is None:
        reason = (
            "no Edge or Chrome was found; install one or set ATLAS_BROWSER to the path "
            "of its program"
        )
    else:
        try:
            return export("svg", image_format, chosen=resolved), None
        except ExportError as error:
            reason = str(error)
    return export("svg"), f"only SVG figures, no {image_format.upper()}: {reason}"


def load_content(
    repo: Path,
    *,
    brief: AtlasBrief,
    max_depth: int = 4,
    detail: str = "overview",
    expand: Sequence[str] = (),
    session: AtlasSession | None = None,
    arch_spec: dict | None = None,
    graph: RepoGraph | None = None,
) -> AtlasContent:
    """Analyze a repository, with the settings of ``build_atlas``."""
    overrides = SessionOverrides() if session is None else session.overrides
    arch_spec = load_arch_spec(repo) if arch_spec is None else _object(arch_spec, "the blueprint")
    raw = analyze_repo(repo, max_depth=max_depth) if graph is None else graph
    graph, system_map, story = _mapped(repo, raw, session, detail=detail, expand=expand)
    steps = _main_route_steps(story)
    renames = dict(overrides.rename_areas)
    names = [area.name for area in system_map.areas]

    def known(name: str, what: str) -> str:
        name = name if name in names else renames.get(name, name)
        if name not in names:
            raise ValueError(
                f"{what} is an unknown area: {name!r}; " f"valid: {', '.join(names) or 'none'}"
            )
        return name

    if overrides.focus_area is not None:
        system_map = replace(system_map, focus=known(overrides.focus_area, "focus"))
    scoped = _scoped_area(brief)
    if scoped is not None:
        brief = replace(brief, scope=_AREA_PREFIX + known(scoped, "scope"))
    views = build_atlas_views(graph, system_map, brief=brief, story={"main_route": steps})
    return AtlasContent(graph, system_map, brief, views, _renamed_links(arch_spec, renames))


def _mapped(
    repo: Path,
    graph: RepoGraph,
    session: AtlasSession | None = None,
    *,
    detail: str = "overview",
    expand: Sequence[str] = (),
) -> tuple[RepoGraph, SystemMap, dict]:
    """``graph``, which is that of ``repo``, and its map as the reports show them.

    The overrides of ``session`` are applied, also to the story, which is returned too.
    """
    overrides = SessionOverrides() if session is None else session.overrides
    areas, story = load_map_files(repo)
    told = _story(overrides, story or {})
    # The map does not know the main route, which only the views use.
    story = {key: value for key, value in told.items() if key != "main_route"}
    if overrides.exclude_paths:
        build_map(graph, areas=areas, story=story)  # check the files before changing them
        graph = _without(graph, overrides.exclude_paths)
        areas, story = _pruned(graph, areas, story)

    originals = _original_names(session)
    system_map = build_map(
        graph,
        areas=areas,
        story=story,
        detail=detail,
        expand=[
            originals.get(name, name) for name in ((expand,) if isinstance(expand, str) else expand)
        ],
    )
    return graph, _renamed(system_map, dict(overrides.rename_areas)), told


def _original_names(session: AtlasSession | None) -> dict[str, str]:
    """The own name of each area that ``session`` renames, by the name that it gives it."""
    return (
        {}
        if session is None
        else {new: old for old, new in dict(session.overrides.rename_areas).items()}
    )


def atlas_profile(repo: Path, brief: AtlasBrief) -> DesignProfile:
    """The design of ``brief``, whose path is relative to ``repo``, else that of ``repo``."""
    if brief.design in BUILTIN_PRESETS:
        return load_profile(brief.design)
    if brief.design is not None:
        return load_profile(repo / brief.design)
    # Only a repository with a profile needs the loader's stricter path checks,
    # which reject network locations.
    if os.path.lexists(repo / PROFILE_FILENAME):
        return load_profile(repo_root=repo)
    return load_profile()


def _scoped_area(brief: AtlasBrief) -> str | None:
    """The area that is the brief's scope, if one is."""
    if brief.scope.startswith(_AREA_PREFIX):
        return brief.scope.removeprefix(_AREA_PREFIX)
    return None


def _main_route_steps(story: dict) -> object:
    """The steps of the main route, as ``build_atlas_views`` reads them.

    They are the story's ``main_route``, else they come from its ``routes``: the one
    with the title "Main route", which a session exports, else the first one.
    """
    if story.get("main_route"):
        return story["main_route"]
    where = f"routes in {STORY_FILENAME}"
    routes = [
        _object(route, f"route of {where}") for route in _list(story.get("routes", []), where)
    ]
    if not routes:
        return None
    route = next((r for r in routes if r.get("title") == _MAIN_ROUTE), routes[0])
    back = {
        item.get("from"): item.get("to")
        for item in (
            _object(item, f"goes_back of {where}")
            for item in _list(route.get("goes_back", []), f"goes_back of {where}")
        )
        if isinstance(item.get("from"), str)
    }
    steps = []
    for step in _list(route.get("steps", []), f"steps of {where}"):
        step = _object(step, f"step of {where}")
        label = step.get("label", step.get("name"))
        steps.append(
            {
                "label": label,
                "detail": step.get("detail", step.get("role", "")),
                "stop": step.get("stop", step.get("can_end_as", "")),
                "loop": step.get("loop", back.get(label, "") if isinstance(label, str) else ""),
            }
        )
    return steps


def _is_within(path: str, excluded: str) -> bool:
    """Whether ``path`` is the file or folder ``excluded`` of a session, or in that folder."""
    wanted = PurePosixPath(excluded.replace("\\", "/")).as_posix()
    return path == wanted or path.startswith(f"{wanted}/")


def _without(graph: RepoGraph, paths: Iterable[str]) -> RepoGraph:
    """``graph`` as it would be without the files and folders at ``paths``."""
    everything = {m.path for m in graph.modules} | {e.path for e in graph.parse_errors}
    excluded: set[str] = set()
    for path in paths:
        found = {p for p in everything if _is_within(p, path)}
        if not found:
            raise ValueError(f"excluded path matches no Python file: {path!r}")
        excluded |= found

    modules = tuple(m for m in graph.modules if m.path not in excluded)
    gone = {m.name for m in graph.modules if m.path in excluded}
    dependencies = tuple(d for d in graph.dependencies if not gone & {d.source, d.target})
    # Deleting modules cannot create new cycles; restrict to prior cycle members so
    # lazy / TYPE_CHECKING imports never resurrect excluded cycles.
    cyclic = {name for cycle in graph.cycles for name in cycle} - gone
    return replace(
        graph,
        modules=modules,
        dependencies=dependencies,
        cycles=_cycles(
            {m.name: m for m in modules if m.name in cyclic},
            {
                (d.source, d.target)
                for d in dependencies
                if d.source in cyclic and d.target in cyclic
            },
        ),
        flows=tuple(
            replace(
                flow,
                steps=tuple(step for step in flow.steps if step.rpartition(":")[0] not in gone),
            )
            for flow in graph.flows
            if flow.module not in gone
        ),
        parse_errors=tuple(e for e in graph.parse_errors if e.path not in excluded),
    )


def _pruned(graph: RepoGraph, areas: dict | None, story: dict) -> tuple[dict | None, dict]:
    """``areas`` and ``story``, which are valid, without what ``graph`` lacks."""
    if areas is None:
        files = {file.path for file in _automatic_scope(graph)[1]}
    else:
        files = {file.path for file in _named_scope(graph, areas["scope"])[1]}
        # A file belongs to the longest path that matches it.
        listed = [path for area in areas["areas"] for path in area["paths"]]
        used = {
            max((p for p in listed if _matches(p, file)), key=len, default="") for file in files
        }
        areas = {
            **areas,
            "areas": [
                {
                    **area,
                    "paths": [p for p in area["paths"] if any(_matches(p, file) for file in files)],
                }
                for area in areas["areas"]
                if used.intersection(area["paths"])
            ],
        }
    names = {area.name for area in build_map(graph, areas=areas).areas}
    story = dict(story)
    if "areas" in story:
        story["areas"] = [area for area in story["areas"] if area["name"] in names]
    if story.get("focus") not in names:
        story.pop("focus", None)
    if "show" in story:
        story["show"] = [path for path in story["show"] if path in files]
    return areas, story


def _renamed(system_map: SystemMap, renames: dict[str, str]) -> SystemMap:
    """``system_map`` with other names for its areas."""
    names = [area.name for area in system_map.areas]
    for old in renames:
        if old not in names:
            raise ValueError(
                f"cannot rename unknown area {old!r}; " f"valid: {', '.join(names) or 'none'}"
            )

    def new(name: str) -> str:
        return renames.get(name, name)

    def each(group: Iterable[str]) -> tuple[str, ...]:
        return tuple(map(new, group))

    if len(set(each(names))) < len(names):
        raise ValueError(f"renamed areas must have different names: {', '.join(each(names))}")
    return replace(
        system_map,
        focus=None if system_map.focus is None else new(system_map.focus),
        tangles=tuple(map(each, system_map.tangles)),
        bands=tuple(
            Band(band.name, band.note, tuple(map(each, band.rows))) for band in system_map.bands
        ),
        foundations=each(system_map.foundations),
        areas=tuple(replace(area, name=new(area.name)) for area in system_map.areas),
        connections=tuple(
            replace(c, source=new(c.source), target=new(c.target)) for c in system_map.connections
        ),
    )


def _renamed_links(arch_spec: dict | None, renames: dict[str, str]) -> dict | None:
    """``arch_spec`` with other names for the areas that it links to.

    What is not valid is left as it is, for whoever checks the blueprint.
    """
    if not isinstance(arch_spec, dict) or not renames:
        return arch_spec

    def renamed(diagram: object) -> object:
        if not isinstance(diagram, dict) or not isinstance(diagram.get("nodes"), list):
            return diagram
        return {
            **diagram,
            "nodes": [
                (
                    {**node, "area": renames.get(node["area"], node["area"])}
                    if isinstance(node, dict) and isinstance(node.get("area"), str)
                    else node
                )
                for node in diagram["nodes"]
            ],
        }

    spec = renamed(arch_spec)
    assert isinstance(spec, dict)
    return {**spec, "flow": renamed(spec["flow"])} if "flow" in spec else spec
