"""Render a :class:`RepoGraph` as Mermaid diagrams, Markdown and HTML.

The HTML report has five tabs, each of which answers one question of a reader. Their
content comes from ``system_map`` and ``views``; this module only writes it down. The
report is one file without third-party code or network access, and its colors and fonts
come from a :class:`DesignProfile`. The Mermaid sources carry no design profile styling.

``build_atlas`` goes all the way from a repository to its reports, in memory.

Every name, path and label comes from the analyzed repository and is therefore
untrusted: it is escaped for whichever format it is written into.
"""
from __future__ import annotations

import html
import json
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path, PurePosixPath

from repo_atlas.analyzer import _cycles, analyze_repo
from repo_atlas.brief import AtlasBrief, load_brief
from repo_atlas.design import (
    BUILTIN_PRESETS,
    PROFILE_FILENAME,
    DesignProfile,
    load_profile,
    render_tokens_css,
)
from repo_atlas.map_view import docstring_hints, render_map
from repo_atlas.models import RepoGraph
from repo_atlas.session import _MAIN_ROUTE, AtlasSession, SessionOverrides, _story
from repo_atlas.system_map import (
    STORY_FILENAME,
    Band,
    SystemMap,
    _automatic_scope,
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

def _clean(text: str) -> str:
    """Collapse ``text`` to one line of printable characters."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def _label(text: str) -> str:
    """A quoted Mermaid label showing ``text`` literally."""
    text = _clean(text)
    special = _MERMAID_SPECIAL
    # Mermaid's preprocessor mangles entities after a colon on "style" lines.
    if "style" in text or "classDef" in text:
        special = special | {":"}
    escaped = "".join(
        _MERMAID_NAMED.get(c, f"#{ord(c)};") if c in special else c for c in text)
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
    the import edges between layer IDs."""
    groups: dict[str, dict[str, list[str]]] = {}
    for module in sorted(graph.modules):
        layers = groups.setdefault(module.package, {})
        layers.setdefault(module.layer, []).append(module.name)

    node_ids = _ids("m", (m.name for m in graph.modules))
    package_ids = _ids("p", groups)
    layer_ids = _ids("l", ((p, layer) for p, layers in groups.items() for layer in layers))
    order = {layer: index for index, layer in enumerate(_LAYERS)}
    packages = [
        (package_ids[package], package or "(top level)", [
            (layer_ids[package, layer], layer,
             [(node_ids[name], name) for name in groups[package][layer]])
            for layer in sorted(groups[package], key=lambda n: (order.get(n, len(order)), n))
        ])
        for package in sorted(groups)
    ]

    group_of = {m.name: layer_ids[m.package, m.layer] for m in graph.modules}
    edges = {(group_of[d.source], group_of[d.target]) for d in graph.dependencies
             if d.source in group_of and d.target in group_of}
    return packages, sorted((s, t) for s, t in edges if s != t)


def _chains(graph: RepoGraph) -> list[list[tuple[str, str]]]:
    """``(node_id, label)`` chains, one per flow: its label, then its steps."""
    # Flows never share nodes: merging them would suggest paths that do not exist.
    return [
        [(f"f{index}", flow.label)]
        + [(f"f{index}_{number}", step)
           for number, step in enumerate(flow.steps or (flow.entrypoint,))]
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
    lines = [f"# {_md(_title(graph))}", "", "## Summary", "",
             "| Metric | Count |", "| --- | ---: |"]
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
body { max-width: 1280px; margin: 0 auto; padding: 16px 24px 32px; background: var(--paper);
  color: var(--ink); font: 16px/24px var(--font-body); }
h1, h2, h3 { font-family: var(--font-display); font-weight: 500; overflow-wrap: anywhere; }
h1 { margin: 0; font-size: 24px; line-height: 32px; }
h2 { margin: 24px 0 8px; font-size: 24px; line-height: 32px; }
h3 { margin: 24px 0 8px; font-size: 18px; line-height: 24px; }
button, select, input { color: var(--ink); background: var(--paper); font: inherit; }
button, select, summary { cursor: pointer; }
button:focus-visible, summary:focus-visible, select:focus-visible, input:focus-visible {
  outline: 2px solid var(--accent); outline-offset: 2px; }
.masthead { display: flex; flex-wrap: wrap; gap: 8px 16px; align-items: center; }
.masthead h1 { flex: 1 1 240px; }
.badge { margin: 0; padding: 0 8px; color: var(--muted); border: 1px solid var(--rule);
  border-radius: var(--radius); font: 12px/24px var(--font-mono); }
.badge strong { color: var(--accent); font-weight: 600; }
.theme-toggle, select, input[type=search] { padding: 4px 12px; border: 1px solid var(--rule);
  border-radius: var(--radius); font-size: 14px; }
.theme-toggle:hover { border-color: var(--accent); }
.facts { margin: 4px 0 8px; color: var(--muted); font-size: 14px; overflow-wrap: anywhere; }
[role=tablist] { display: flex; flex-wrap: wrap; border-bottom: 1px solid var(--rule); }
[role=tab] { padding: 8px 16px; border: 0; border-bottom: 2px solid var(--paper);
  color: var(--muted); }
[role=tab][aria-selected=true] { border-bottom-color: var(--accent); color: var(--ink); }
[role=tabpanel] { padding-top: 16px; }
.note { max-width: 800px; color: var(--muted); }
/* The map is wider than the page, so it may use the margins of a wide window. */
#panel-map .system-map { width: min(1440px, 100vw - 48px);
  margin: 0 calc((100% - min(1440px, 100vw - 48px)) / 2); }
.jump { padding: 0; border: 0; background: none; color: var(--accent); text-align: left;
  text-decoration: underline; overflow-wrap: anywhere; }
.route { max-width: 800px; padding-left: 32px; }
.route li { padding: 8px 0; border-bottom: 1px solid var(--rule); overflow-wrap: anywhere; }
.route p { margin: 4px 0 0; }
.route .stop { color: var(--danger); }
.route .loop { color: var(--accent); }
.controls { display: flex; flex-wrap: wrap; gap: 8px 24px; align-items: center;
  margin: 0 0 16px; }
.controls input[type=search] { width: min(360px, 100%); }
.region { display: grid; grid-template-columns: 1fr 2fr 1fr; gap: 24px; align-items: start; }
.region > div { min-width: 0; padding: 0 16px 16px; border: 1px solid var(--rule);
  border-radius: var(--radius); }
.region .inside { background: var(--accent-tint); border-color: var(--accent); }
.region ul { margin: 0; padding: 0; list-style: none; }
.region li { padding: 4px 0; overflow-wrap: anywhere; }
@media (max-width: 800px) { .region { grid-template-columns: 1fr; } }
.path { font: 13px/20px var(--font-mono); }
.doc { display: block; color: var(--muted); font-size: 14px; line-height: 20px; }
.count { color: var(--muted); font-size: 14px; }
.tangled { padding: 8px 16px; background: var(--danger-tint); border: 1px solid var(--danger);
  border-radius: var(--radius); overflow-wrap: anywhere; }
.scroll { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; }
th, td { padding: 8px 12px 8px 0; border-bottom: 1px solid var(--rule); text-align: left;
  vertical-align: top; font-size: 14px; line-height: 20px; }
td { overflow-wrap: anywhere; min-width: 64px; }
th { background: var(--paper-alt); color: var(--muted); font-weight: 500; white-space: nowrap; }
th:first-child, td:first-child { padding-left: 12px; min-width: 240px; }
footer { margin-top: 32px; padding-top: 16px; border-top: 1px solid var(--rule);
  color: var(--muted); font-size: 14px; }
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
  function label() { toggle.textContent = 'Switch to ' + next() + ' theme'; }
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
    areaSelect.value = name;
    showArea(name);
    select(tab);
    tab.focus({ preventScroll: true });
    tablist.scrollIntoView({ block: 'nearest' });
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


def _esc(text: str) -> str:
    return html.escape(_clean(text))


def _count(number: int, noun: str) -> str:
    return f"{number:,} {noun}" + ("" if number == 1 else "s")


def _jump(area: str) -> str:
    """A link to ``area`` in the Areas tab."""
    return (f'<button type="button" class="jump" data-goto="{html.escape(area)}">'
            f"{_esc(area)}</button>")


def _path(path: str) -> str:
    return f'<span class="path">{_esc(path)}</span>'


def _table(headings: tuple[str, ...], rows: Iterable[tuple[str, ...]]) -> str:
    """A table whose ``rows`` are HTML already."""
    head = "".join(f'<th scope="col">{html.escape(heading)}</th>' for heading in headings)
    body = "\n".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f'<div class="scroll"><table>\n<tr>{head}</tr>\n{body}\n</table></div>'


def _fact_line(facts: FactsSummary, left_out: int) -> str:
    parts = [_count(facts.areas, "area"), _count(facts.files, "file"),
             _count(facts.lines, "line"), _count(facts.tangles, "tangle"),
             f"scope: {_esc(facts.scope)}"]
    if facts.scope == "full-repo" and left_out:
        parts.append(f"{_count(left_out, 'more file')} outside the map")
    return f'<p class="facts" id="facts">{" · ".join(parts)}</p>'


def _route_panel(route: MainRouteView, hints: Mapping[str, str], audience: str) -> str:
    parts = ["<h2>What happens when it runs</h2>"]
    if route.selected:
        parts.append(f"<p>Starts at {_path(route.selected)}</p>")
    items = []
    for step in route.steps:
        # Only automatic steps are areas; a story may call its steps anything.
        automatic = route.source == "automatic"
        lines = [_jump(step.label) if automatic else f"<strong>{_esc(step.label)}</strong>"]
        detail = step.detail or (hints.get(step.label, "") if automatic else "")
        if detail:
            lines.append(f"<p>{_esc(detail)}</p>")
        if step.stop_reason:
            lines.append(f'<p class="stop">Can stop here: {_esc(step.stop_reason)}</p>')
        if step.loop_to:
            lines.append(f'<p class="loop">Can go back to: {_esc(step.loop_to)}</p>')
        items.append(f"<li>{''.join(lines)}</li>")
    if items:
        parts.append('<ol class="route">\n' + "\n".join(items) + "\n</ol>")
    parts.append(f'<p class="note">{_esc(route.note)}</p>')
    if len(route.entrypoints) > 1 or (route.entrypoints and not route.selected):
        opened = " open" if audience == "maintainer" else ""
        listed = "".join(f"<li>{_path(name)}</li>" for name in route.entrypoints)
        parts.append(f"<details{opened}><summary>All entrypoints "
                     f"({len(route.entrypoints):,})</summary>\n<ul>{listed}</ul></details>")
    return "\n".join(parts)


def _neighbours(areas: tuple[tuple[str, int], ...], empty: str) -> str:
    if not areas:
        return f'<p class="note">{empty}</p>'
    return "<ul>" + "".join(
        f'<li>{_jump(name)} <span class="count">{_count(imports, "import")}</span></li>'
        for name, imports in areas) + "</ul>"


def _region(area: AreaDetailView, hint: str, audience: str) -> str:
    files = []
    for file in area.files:
        lines = ("" if audience == "executive" else
                 f' <span class="count">{_count(file["lines"], "line")}</span>')
        doc = f'<span class="doc">{_esc(file["doc"])}</span>' if _clean(file["doc"]) else ""
        files.append(f"<li>{_path(file['path'])}{lines}{doc}</li>")
    about = _esc(area.role or hint)
    return "\n".join([
        f'<article data-region="{html.escape(area.name)}">',
        f"<h2>{_esc(area.name)}</h2>",
        *([f"<p>{about}</p>"] if about else []),
        f'<p class="count">{_count(area.file_count, "file")} · '
        f'{_count(area.line_count, "line")}</p>',
        '<div class="region">',
        f"<div><h3>Who uses it</h3>{_neighbours(area.callers, 'No other area imports it.')}"
        "</div>",
        f'<div class="inside"><h3>Files</h3><ul>{"".join(files)}</ul></div>',
        "<div><h3>What it needs</h3>"
        f"{_neighbours(area.dependencies, 'It imports no other area.')}</div>",
        "</div>", "</article>"])


def _areas_panel(areas: tuple[AreaDetailView, ...], hints: Mapping[str, str], audience: str,
                 chosen: str | None) -> str:
    if not areas:
        return '<p class="note">There are no areas to show.</p>'
    options = "".join(
        f'<option value="{html.escape(area.name)}"{" selected" if area.name == chosen else ""}>'
        f"{_esc(area.name)}</option>" for area in areas)
    return "\n".join([
        '<p class="controls" id="area-controls" hidden><label for="area-select">Area</label>'
        f'<select id="area-select" autocomplete="off">{options}</select></p>',
        *(_region(area, hints.get(area.name, ""), audience) for area in areas)])


def _health_panel(health: HealthView) -> str:
    def section(title: str, count: int, about: str, content: str, empty: str) -> str:
        shown = f'<p class="note">{about}</p>\n{content}' if count else (
            f'<p class="note">{empty}</p>')
        return f"<h2>{title} ({count:,})</h2>\n{shown}"

    def files(entries: tuple[dict, ...]) -> str:
        return _table(("File", "Area", "Lines"), (
            (_path(entry["path"]), _jump(entry["area"]), f"{entry['lines']:,}")
            for entry in entries))

    tangles = []
    if health.area_tangles:
        tangles.append("<h3>Between areas</h3>")
        tangles += [f'<p class="tangled">{", ".join(map(_jump, tangle))}</p>'
                    for tangle in health.area_tangles]
    if health.file_cycles:
        tangles.append("<h3>Between files</h3>")
        tangles += [f'<p class="tangled">{", ".join(map(_path, cycle))}</p>'
                    for cycle in health.file_cycles]
    return "\n".join([
        section("Tangles", len(health.area_tangles) + len(health.file_cycles),
                "Each box holds parts that depend on each other, so a change to one can "
                "break the others.", "\n".join(tangles),
                "No areas or files depend on each other in a circle."),
        section("Unreadable files", len(health.unreadable),
                "These could not be parsed, so what they import and call is missing here.",
                _table(("File", "Error"), ((_path(entry["path"]), _esc(entry["error"]))
                                           for entry in health.unreadable)),
                "No unreadable files in this scope."),
        section("Large files", len(health.large_files),
                "Long files take more time to understand and to change safely.",
                files(health.large_files), "No file is unusually long."),
        section("Apparently unused", len(health.apparently_unused),
                _esc(health.unused_note), files(health.apparently_unused),
                "Every file is imported somewhere or starts something."),
    ])


def _index_panel(index: tuple[IndexRow, ...], scope: str, audience: str) -> str:
    full = audience == "maintainer"

    def modules(names: tuple[str, ...]) -> str:
        if not full or not names:
            return f"{len(names):,}"
        return f"{len(names):,}: {', '.join(map(_path, names))}"

    rows = []
    for row in index:
        doc = f'<span class="doc">{_esc(row.doc)}</span>' if _clean(row.doc) else ""
        name = f'<span class="doc">{_esc(row.name)}</span>' if full else ""
        cells = (_path(row.path) + name + doc, _jump(row.area) if row.area else "–",
                 f"{row.lines:,}", modules(row.imports), modules(row.imported_by))
        words = _esc(f"{row.path} {row.name} {row.area} {row.doc}")
        test = " data-test" if row.is_test_or_doc else ""
        rows.append(f'<tr data-search="{words}"{test}>'
                    + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
    checked = " checked" if scope == "full-repo" else ""
    head = "".join(f'<th scope="col">{heading}</th>'
                   for heading in ("File", "Area", "Lines", "Imports", "Imported by"))
    return "\n".join([
        '<div class="controls" id="index-controls" hidden>',
        '<input type="search" id="index-search" aria-label="Search files" autocomplete="off" '
        'placeholder="Search path, area or description">',
        '<label><input type="checkbox" id="index-tests" autocomplete="off"'
        f"{checked}> Include tests &amp; docs</label>",
        '<span class="count" id="index-count" role="status"></span>',
        "</div>",
        f'<div class="scroll"><table id="index-table">\n<thead><tr>{head}</tr></thead>\n<tbody>',
        *rows, "</tbody>\n</table></div>"])


def render_html(graph: RepoGraph, *, profile: DesignProfile | None = None,
                system_map: SystemMap | None = None, brief: AtlasBrief | None = None,
                views: AtlasViews | None = None) -> str:
    """A single-file viewer with a tab for each question of a reader.

    ``profile`` sets its design; the default is the default preset. ``system_map`` is
    the map of ``graph``; the default is the one without an areas or a story file.
    ``brief`` says who it is for: an executive gets no index and no line counts of
    files, and a maintainer gets every name. If its scope is an area, the viewer opens
    there. ``views`` are what the tabs say; the default is worked out from the rest.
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
    chosen = _scoped_area(brief)
    if chosen not in {area.name for area in views.areas}:
        chosen = None

    panels = [
        ("map", "Map", render_map(system_map, hints)),
        ("route", "Main route", _route_panel(views.main_route, hints, brief.audience)),
        ("areas", "Areas", _areas_panel(views.areas, hints, brief.audience, chosen)),
        ("health", "Health", _health_panel(views.health)),
    ]
    if brief.audience != "executive":
        panels.append(("index", "Index",
                       _index_panel(views.index, brief.scope, brief.audience)))
    tabs = "\n".join(
        f'<button type="button" role="tab" id="tab-{key}" aria-controls="panel-{key}">'
        f"{heading}</button>"
        for key, heading, _ in panels)
    sections = "\n".join(
        f'<section role="tabpanel" id="panel-{key}" aria-labelledby="tab-{key}">\n'
        f"{content}\n</section>"
        for key, _, content in panels)
    title = html.escape(_title(graph))
    badge = _esc(profile.name)
    if profile.brand.label.strip():
        badge = f"<strong>{_esc(profile.brand.label)}</strong> · {badge}"
    footer = (f"<footer>{_esc(profile.brand.footer)}</footer>\n"
              if profile.brand.footer.strip() else "")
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
<header class="masthead">
<h1>{title}</h1>
<p class="badge">{badge}</p>
<button type="button" class="theme-toggle" id="theme-toggle" hidden>Switch theme</button>
</header>
{_fact_line(views.facts, system_map.left_out_files)}
<div role="tablist" aria-label="Views" data-start="tab-{"areas" if chosen else "map"}" hidden>
{tabs}
</div>
{sections}
{footer}<script>{_SCRIPT}</script>
</body>
</html>
"""


# -- The whole atlas -------------------------------------------------------

_AREA_PREFIX = "area:"


def build_atlas(repo_root: Path, *, brief: AtlasBrief | None = None,
                profile: DesignProfile | None = None, max_depth: int = 4,
                detail: str = "overview", expand: Sequence[str] = (),
                session: AtlasSession | None = None) -> dict[str, str]:
    """Analyze a repository and return its ``graph.json``, ``report.md`` and ``report.html``.

    Nothing is written. The brief is ``brief``, else that of ``session``, else the
    repository's own. The design is ``profile``, else the one that the brief names, else
    the repository's own. The overrides of ``session`` apply to all reports: excluded
    paths are left out as if they did not exist. An area may be called by its own name or
    by the one that the session gives it. Raises ``ValueError`` for invalid settings and
    ``OSError`` if the repository cannot be read.
    """
    return render_atlas(repo_root, brief=brief, profile=profile, max_depth=max_depth,
                        detail=detail, expand=expand, session=session)[1]


def render_atlas(repo_root: Path, *, brief: AtlasBrief | None = None,
                 profile: DesignProfile | None = None, max_depth: int = 4,
                 detail: str = "overview", expand: Sequence[str] = (),
                 session: AtlasSession | None = None) -> tuple[RepoGraph, dict[str, str]]:
    """Like ``build_atlas``, but also returns the graph, for reports of other formats."""
    repo = Path(repo_root)
    if brief is None:
        brief = load_brief(repo_root=repo) if session is None else session.brief
    if profile is None:
        profile = atlas_profile(repo, brief)
    overrides = SessionOverrides() if session is None else session.overrides
    areas, story = load_map_files(repo)
    graph = analyze_repo(repo, max_depth=max_depth)

    # The map does not know the main route, which only the views use.
    story = _story(overrides, story or {})
    steps = _main_route_steps(story)
    story.pop("main_route", None)
    if overrides.exclude_paths:
        build_map(graph, areas=areas, story=story)  # check the files before changing them
        graph = _without(graph, overrides.exclude_paths)
        areas, story = _pruned(graph, areas, story)

    renames = dict(overrides.rename_areas)
    originals = {new: old for old, new in renames.items()}
    system_map = build_map(
        graph, areas=areas, story=story, detail=detail,
        expand=[originals.get(name, name)
                for name in ((expand,) if isinstance(expand, str) else expand)])
    system_map = _renamed(system_map, renames)
    names = [area.name for area in system_map.areas]

    def known(name: str, what: str) -> str:
        name = name if name in names else renames.get(name, name)
        if name not in names:
            raise ValueError(f"{what} is an unknown area: {name!r}; "
                             f"valid: {', '.join(names) or 'none'}")
        return name

    if overrides.focus_area is not None:
        system_map = replace(system_map, focus=known(overrides.focus_area, "focus"))
    scoped = _scoped_area(brief)
    if scoped is not None:
        brief = replace(brief, scope=_AREA_PREFIX + known(scoped, "scope"))
    views = build_atlas_views(graph, system_map, brief=brief, story={"main_route": steps})
    return graph, {
        "graph.json": json.dumps(graph.to_dict(), indent=2) + "\n",
        "report.md": render_markdown(graph),
        "report.html": render_html(graph, profile=profile, system_map=system_map,
                                   brief=brief, views=views),
    }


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
    routes = [_object(route, f"route of {where}")
              for route in _list(story.get("routes", []), where)]
    if not routes:
        return None
    route = next((r for r in routes if r.get("title") == _MAIN_ROUTE), routes[0])
    back = {item.get("from"): item.get("to") for item in (
        _object(item, f"goes_back of {where}")
        for item in _list(route.get("goes_back", []), f"goes_back of {where}"))
        if isinstance(item.get("from"), str)}
    steps = []
    for step in _list(route.get("steps", []), f"steps of {where}"):
        step = _object(step, f"step of {where}")
        label = step.get("label", step.get("name"))
        steps.append({
            "label": label,
            "detail": step.get("detail", step.get("role", "")),
            "stop": step.get("stop", step.get("can_end_as", "")),
            "loop": step.get("loop", back.get(label, "") if isinstance(label, str) else ""),
        })
    return steps


def _without(graph: RepoGraph, paths: Iterable[str]) -> RepoGraph:
    """``graph`` as it would be without the files and folders at ``paths``."""
    everything = {m.path for m in graph.modules} | {e.path for e in graph.parse_errors}
    excluded: set[str] = set()
    for path in paths:
        wanted = PurePosixPath(path.replace("\\", "/")).as_posix()
        found = {p for p in everything if p == wanted or p.startswith(f"{wanted}/")}
        if not found:
            raise ValueError(f"excluded path matches no Python file: {path!r}")
        excluded |= found

    modules = tuple(m for m in graph.modules if m.path not in excluded)
    gone = {m.name for m in graph.modules if m.path in excluded}
    dependencies = tuple(d for d in graph.dependencies if not gone & {d.source, d.target})
    return replace(
        graph, modules=modules, dependencies=dependencies,
        cycles=_cycles({m.name: m for m in modules},
                       {(d.source, d.target) for d in dependencies}),
        flows=tuple(
            replace(flow, steps=tuple(
                step for step in flow.steps if step.rpartition(":")[0] not in gone))
            for flow in graph.flows if flow.module not in gone),
        parse_errors=tuple(e for e in graph.parse_errors if e.path not in excluded))


def _pruned(graph: RepoGraph, areas: dict | None, story: dict) -> tuple[dict | None, dict]:
    """``areas`` and ``story``, which are valid, without what ``graph`` lacks."""
    if areas is None:
        files = {file.path for file in _automatic_scope(graph)[1]}
    else:
        files = {file.path for file in _named_scope(graph, areas["scope"])[1]}
        # A file belongs to the longest path that matches it.
        listed = [path for area in areas["areas"] for path in area["paths"]]
        used = {max((p for p in listed if _matches(p, file)), key=len, default="")
                for file in files}
        areas = {**areas, "areas": [
            {**area, "paths": [p for p in area["paths"]
                               if any(_matches(p, file) for file in files)]}
            for area in areas["areas"] if used.intersection(area["paths"])]}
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
            raise ValueError(f"cannot rename unknown area {old!r}; "
                             f"valid: {', '.join(names) or 'none'}")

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
        bands=tuple(Band(band.name, band.note, tuple(map(each, band.rows)))
                    for band in system_map.bands),
        foundations=each(system_map.foundations),
        areas=tuple(replace(area, name=new(area.name)) for area in system_map.areas),
        connections=tuple(replace(c, source=new(c.source), target=new(c.target))
                          for c in system_map.connections))
