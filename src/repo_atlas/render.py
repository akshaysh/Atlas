"""Render a :class:`RepoGraph` as Mermaid diagrams, Markdown and HTML.

Every name, path and label comes from the analyzed repository and is therefore
untrusted: it is escaped for whichever format it is written into.
"""
from __future__ import annotations

import html
import re
from collections.abc import Iterable
from pathlib import PurePosixPath

from repo_atlas.models import RepoGraph

# The HTML report needs no build step; Mermaid itself is loaded from a CDN, pinned
# by version and hash. Offline, the report shows the diagram sources instead.
_MERMAID_URL = "https://cdn.jsdelivr.net/npm/mermaid@11.4.1/dist/mermaid.min.js"
_MERMAID_SRI = "sha384-rbtjAdnIQE/aQJGEgXrVUlMibdfTSa4PQju4HDhN3sR2PmaKFzhEafuePsl9H/9I"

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


def render_architecture_mermaid(graph: RepoGraph) -> str:
    """Modules grouped by package and layer, with the imports between groups."""
    lines = ["flowchart TD"]
    if not graph.modules:
        return "\n".join([*lines, '    empty["No Python modules found"]'])

    groups: dict[str, dict[str, list[str]]] = {}
    for module in sorted(graph.modules):
        layers = groups.setdefault(module.package, {})
        layers.setdefault(module.layer, []).append(module.name)

    node_ids = _ids("m", (m.name for m in graph.modules))
    package_ids = _ids("p", groups)
    layer_ids = _ids("l", ((p, layer) for p, layers in groups.items() for layer in layers))
    order = {layer: index for index, layer in enumerate(_LAYERS)}
    for package in sorted(groups):
        lines.append(f"    subgraph {package_ids[package]}[{_label(package or '(top level)')}]")
        for layer in sorted(groups[package], key=lambda n: (order.get(n, len(order)), n)):
            lines.append(f"        subgraph {layer_ids[package, layer]}[{_label(layer)}]")
            lines.extend(f"            {node_ids[name]}[{_label(name)}]"
                         for name in groups[package][layer])
            lines.append("        end")
        lines.append("    end")

    group_of = {m.name: layer_ids[m.package, m.layer] for m in graph.modules}
    edges = {(group_of[d.source], group_of[d.target]) for d in graph.dependencies
             if d.source in group_of and d.target in group_of}
    lines.extend(f"    {source} --> {target}"
                 for source, target in sorted(edges) if source != target)
    return "\n".join(lines)


def render_flow_mermaid(graph: RepoGraph) -> str:
    """One left-to-right chain for every HTTP route and CLI entrypoint."""
    lines = ["flowchart LR"]
    if not graph.flows:
        return "\n".join([*lines, '    empty["No routes or CLI entrypoints detected"]'])

    # Flows never share nodes: merging them would suggest paths that do not exist.
    for index, flow in enumerate(sorted(graph.flows)):
        previous = f"f{index}"
        lines.append(f"    {previous}([{_label(flow.label)}])")
        for number, step in enumerate(flow.steps or (flow.entrypoint,)):
            node = f"f{index}_{number}"
            lines.append(f"    {node}[{_label(step)}]")
            lines.append(f"    {previous} --> {node}")
            previous = node
    return "\n".join(lines)


def render_dependency_mermaid(graph: RepoGraph) -> str:
    """Module imports, with the members and edges of cycles highlighted."""
    lines = ["flowchart LR"]
    edges = sorted({(d.source, d.target) for d in graph.dependencies})
    names = {m.name for m in graph.modules}
    names.update(name for edge in edges for name in edge)
    if not names:
        return "\n".join([*lines, '    empty["No Python modules found"]'])

    node_ids = _ids("m", names)
    component = {name: index for index, cycle in enumerate(graph.cycles) for name in cycle}
    lines.extend(f"    {node_ids[name]}[{_label(name)}]" for name in sorted(names))

    cyclic_edges: list[str] = []
    for index, (source, target) in enumerate(edges):
        cyclic = source in component and component[source] == component.get(target)
        arrow = "==>|cycle|" if cyclic else "-->"
        lines.append(f"    {node_ids[source]} {arrow} {node_ids[target]}")
        if cyclic:
            cyclic_edges.append(str(index))  # linkStyle counts edges in order

    members = [node_ids[name] for name in sorted(component) if name in node_ids]
    if members:
        lines.append(f"    classDef cycle {_CYCLE_STYLE}")
        lines.append(f"    class {','.join(members)} cycle")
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

_CSS = """
body { font-family: system-ui, sans-serif; margin: 2rem; color: #1d2430; }
.metrics { display: flex; gap: 1rem; flex-wrap: wrap; padding: 0; list-style: none; }
.metrics li { border: 1px solid #d5dae1; border-radius: 6px; padding: .5rem 1rem; }
.metrics strong { display: block; font-size: 1.5rem; }
[role=tablist] { border-bottom: 1px solid #d5dae1; }
[role=tab] { background: none; border: 0; border-bottom: 3px solid transparent;
  padding: .5rem 1rem; font: inherit; cursor: pointer; }
[role=tab][aria-selected=true] { border-bottom-color: #2563eb; font-weight: 600; }
.diagram { overflow: auto; }
pre { background: #f4f6f8; padding: 1rem; overflow: auto; }
table { border-collapse: collapse; }
th, td { border: 1px solid #d5dae1; padding: .35rem .7rem; text-align: left;
  vertical-align: top; }
"""

_SCRIPT = """
(function () {
  var tabs = document.querySelectorAll('[role=tab]');
  function select(chosen) {
    tabs.forEach(function (tab) {
      var active = tab === chosen;
      tab.setAttribute('aria-selected', String(active));
      document.getElementById(tab.getAttribute('aria-controls')).hidden = !active;
    });
  }
  tabs.forEach(function (tab) {
    tab.addEventListener('click', function () { select(tab); });
  });
  document.querySelector('[role=tablist]').hidden = false;
  select(tabs[0]);

  var status = document.getElementById('status');
  if (!window.mermaid) {
    status.textContent = 'Mermaid could not be loaded; showing diagram sources.';
    return;
  }
  mermaid.initialize({ startOnLoad: false, securityLevel: 'strict',
                       maxTextSize: 5000000, maxEdges: 20000 });
  // Render one at a time: concurrent renders can interfere with each other.
  var queue = Promise.resolve();
  document.querySelectorAll('.source').forEach(function (details, index) {
    queue = queue.then(function () {
      var source = details.querySelector('pre').textContent;
      return mermaid.render('diagram-' + index, source).then(function (result) {
        details.previousElementSibling.innerHTML = result.svg;
        details.open = false;
      }).catch(function (error) {
        details.previousElementSibling.textContent =
          'Could not render this diagram: ' + error.message;
      });
    });
  });
})();
"""


def _table(headings: tuple[str, ...], rows: list[tuple[str, ...]], empty: str) -> str:
    if not rows:
        return f"<p>{html.escape(empty)}</p>"
    head = "".join(f"<th>{html.escape(h)}</th>" for h in headings)
    body = "\n".join(
        "<tr>" + "".join(f"<td>{html.escape(cell)}</td>" for cell in row) + "</tr>"
        for row in rows)
    return f"<table>\n<tr>{head}</tr>\n{body}\n</table>"


def _details(graph: RepoGraph) -> str:
    return "\n".join([
        "<h2>Entrypoints</h2>",
        _table(("Kind", "Label", "Handler", "Calls"),
               [(f.kind, f.label, f.entrypoint, " → ".join(f.steps)) for f in graph.flows],
               "No routes or CLI entrypoints detected."),
        "<h2>Cycles</h2>",
        _table(("Modules",), [(", ".join(c),) for c in graph.cycles], "No cycles detected."),
        "<h2>Parse errors</h2>",
        _table(("Path", "Error"), [(e.path, e.error) for e in graph.parse_errors],
               "No parse errors."),
    ])


def render_html(graph: RepoGraph) -> str:
    """A single-file tabbed viewer for the diagrams and analysis details."""
    title = html.escape(_title(graph))
    panels = []
    for key, heading, source in _diagrams(graph):
        note = f"<p>{html.escape(_DIAGRAM_NOTES[key])}</p>\n" if key in _DIAGRAM_NOTES else ""
        panels.append((key, heading, (
            f"{note}<div class=\"diagram\"></div>\n"
            "<details class=\"source\" open><summary>Mermaid source</summary>\n"
            f"<pre>{html.escape(source)}</pre>\n</details>")))
    panels.append(("details", "Details", _details(graph)))

    tabs = "\n".join(
        f'<button type="button" role="tab" id="tab-{key}" aria-controls="panel-{key}">'
        f"{heading}</button>"
        for key, heading, _ in panels)
    sections = "\n".join(
        f'<section role="tabpanel" id="panel-{key}" aria-labelledby="tab-{key}">\n'
        f"{content}\n</section>"
        for key, _, content in panels)
    metrics = "\n".join(
        f"<li><strong>{count}</strong>{name}</li>" for name, count in _metrics(graph))
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>{_CSS}</style>
</head>
<body>
<h1>{title}</h1>
<ul class="metrics">
{metrics}
</ul>
<p id="status" role="status"></p>
<div role="tablist" hidden>
{tabs}
</div>
{sections}
<script src="{_MERMAID_URL}" integrity="{_MERMAID_SRI}" crossorigin="anonymous"></script>
<script>{_SCRIPT}</script>
</body>
</html>
"""
