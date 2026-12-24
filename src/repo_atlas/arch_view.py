"""Draw the architecture of a repository as a left-to-right diagram: an HTML fragment.

``build_architecture_diagram`` decides what the diagram says, either from the blueprint
that a repository keeps in ``.atlas-arch.json`` or from its graph and map, and
``render_architecture_panel`` draws it. The look comes from the CSS variables of a design
profile, which this module never sees.

Blueprints, names and roles come from the analyzed repository and are therefore
untrusted: each text is escaped where it is written into the markup, and a kind only ever
selects one of the styles that are known here.

No line needs a search for its way. The gap before each column has a lane for every line
that turns in it and, right of the lanes, room for the labels. A line between two columns
that are not neighbours passes below all of them on a track of its own. A line back to an
earlier column leaves on the left and arrives on the right, so it never wraps around a box.
"""

from __future__ import annotations

import html
import os
import stat
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from repo_atlas.design import _resolve_local
from repo_atlas.map_view import _clean, _escape, _mono_width, _number, _shorten, _text_width
from repo_atlas.models import Module, RepoGraph
from repo_atlas.system_map import (
    _ENTRY_POINTS,
    _SENTENCE_CHARS,
    SystemMap,
    _is_test,
    _list,
    _load,
    _object,
    _optional_text,
    _text,
)
from repo_atlas.views import _locate_areas

ARCH_FILENAME = ".atlas-arch.json"

_MAX_NODES = 40
_MAX_EDGES = 80
_MAX_COLUMN = 7  # the highest that a blueprint may ask for
_LAST_COLUMN = 3  # the highest that is worked out here
_MAX_SUBSYSTEMS = 4
_MAX_FOUNDATIONS = 3
_MAX_EXTERNALS = 2

# How many characters are sure to be drawn whole, for usual text. A longer text is valid,
# but may be shortened in the drawing.
LABEL_LIMITS = {
    "node_title": 20,
    "node_subtitle": 28,
    "node_badge": 12,
    "node_step": 6,
    "zone_label": 22,
    "edge_label": 18,
    "flow_node_label": 28,
    "flow_node_subtitle": 36,
    "flow_edge_label": 16,
}


@dataclass(frozen=True)
class ArchNode:
    id: str
    title: str
    subtitle: str = ""
    badge: str = "SVC"
    kind: str = "service"  # see _NODE_STYLES; any other kind is drawn as a service
    zone: str = ""  # id of an ArchZone
    step: str = ""
    area: str = ""  # the area of the map that a click opens
    column: int | None = None  # None to follow from the edges


@dataclass(frozen=True)
class ArchEdge:
    source: str
    target: str
    label: str = ""
    kind: str = "primary"  # see _EDGE_STYLES; any other kind is drawn as primary


@dataclass(frozen=True)
class ArchZone:
    id: str
    label: str


@dataclass(frozen=True)
class ArchitectureDiagram:
    nodes: tuple[ArchNode, ...]
    edges: tuple[ArchEdge, ...]
    zones: tuple[ArchZone, ...]
    source: str = "automatic"  # automatic | blueprint


# -- Blueprints ------------------------------------------------------------


def load_arch_spec(repo_root: Path) -> dict | None:
    """The blueprint file of a repository, or None if it has none.

    Raises ``ValueError`` for a file that is a link or another reparse point, too large,
    not valid JSON, or that does not describe a valid diagram.
    """
    # flow_view builds on this module, so it can only be imported once this one is loaded.
    from repo_atlas.flow_view import _from_blueprint as flow_from_blueprint

    root = Path(repo_root)
    if _is_reparse_point(root, ARCH_FILENAME):
        raise ValueError(f"cannot read {ARCH_FILENAME}: it is a link or another reparse point")
    spec = _load(root, ARCH_FILENAME)
    if spec is None:
        return None
    # Building checks every item. Edges or zones without any nodes are a mistake as well.
    if any(key in spec for key in ("nodes", "edges", "zones")):
        _from_blueprint(spec)
    if "flow" in spec:
        flow = _object(spec["flow"], f"flow in {ARCH_FILENAME}")
        if flow:
            flow_from_blueprint(flow)
    return spec


def arch_schema() -> dict:
    """A fresh JSON Schema of ``.atlas-arch.json``, for whoever writes a blueprint.

    It lists the kinds that have a style of their own. ``recommended_label_limits`` is an
    annotation: see ``LABEL_LIMITS``. That ids are unique and that edges connect two
    different known nodes cannot be said in a schema, so the descriptions tell it.
    """
    # As in load_arch_spec, flow_view can only be imported once this module is loaded.
    from repo_atlas.flow_view import EDGE_KINDS, NODE_KINDS

    def text(description: str = "", *, required: bool = False) -> dict:
        schema: dict = {"type": "string", "maxLength": _SENTENCE_CHARS}
        if required:
            schema["pattern"] = r"\S"
        return {**schema, "description": description} if description else schema

    def label(limit: str, description: str = "", *, required: bool = False) -> dict:
        advice = f"At most {LABEL_LIMITS[limit]} characters are recommended."
        return text(f"{description} {advice}".strip(), required=required)

    def kind(kinds: Iterable[str], default: str) -> dict:
        return {"type": "string", "enum": list(kinds), "default": default}

    def items(properties: dict, required: list[str], at_most: int, at_least: int = 0) -> dict:
        return {
            "type": "array",
            "minItems": at_least,
            "maxItems": at_most,
            "items": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        }

    def edges(kinds: Iterable[str], default: str, limit: str) -> dict:
        return items(
            {
                "source": text("The id of a node.", required=True),
                "target": text("The id of another node.", required=True),
                "label": label(limit),
                "kind": kind(kinds, default),
            },
            ["source", "target"],
            _MAX_EDGES,
        )

    area = "The exact name of an area of the system map, which a click opens."
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": ARCH_FILENAME,
        "type": "object",
        "properties": {
            "zones": items(
                {
                    "id": text("Unique among the zones.", required=True),
                    "label": label("zone_label", required=True),
                },
                ["id", "label"],
                _MAX_NODES,
            ),
            "nodes": items(
                {
                    "id": text("Unique among the nodes.", required=True),
                    "title": label("node_title", required=True),
                    "subtitle": label("node_subtitle"),
                    "badge": {
                        **label(
                            "node_badge", "Such as EXT, ENTRY, CORE, GATE, REVIEW, " "STORE or SVC."
                        ),
                        "default": "SVC",
                    },
                    "kind": kind(_NODE_STYLES, "service"),
                    "zone": text("The id of a zone."),
                    "step": {**label("node_step", "Such as 01."), "type": ["string", "integer"]},
                    "area": text(f"{area} Leave it out for an external node."),
                    "column": {
                        "type": ["integer", "null"],
                        "minimum": 0,
                        "maximum": _MAX_COLUMN,
                        "description": "Leave it out to follow from the edges.",
                    },
                },
                ["id", "title"],
                _MAX_NODES,
                1,
            ),
            "edges": edges(_EDGE_STYLES, "primary", "edge_label"),
            "flow": {
                "type": "object",
                "properties": {
                    "note": text("Shown below the flowchart."),
                    "nodes": items(
                        {
                            "id": text("Unique among the nodes of the flow.", required=True),
                            "label": label("flow_node_label", required=True),
                            "subtitle": label("flow_node_subtitle"),
                            "kind": kind(NODE_KINDS, "step"),
                            "area": text(area),
                        },
                        ["id", "label"],
                        _MAX_NODES,
                        1,
                    ),
                    "edges": edges(EDGE_KINDS, "branch", "flow_edge_label"),
                },
            },
        },
        # Edges and zones mean nothing without nodes.
        "dependentRequired": {"edges": ["nodes"], "zones": ["nodes"]},
        "recommended_label_limits": dict(LABEL_LIMITS),
    }


def _is_reparse_point(root: Path, filename: str) -> bool:
    """Whether Windows keeps a reparse point of any kind at ``filename``.

    ``lstat`` follows those that do not stand for another file, if a driver handles them.
    The entry in the folder always tells.
    """
    if not os.path.lexists(root / filename):
        return False
    try:
        with os.scandir(_resolve_local(root)) as entries:
            return any(
                getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT
                for entry in entries
                if os.path.normcase(entry.name) == os.path.normcase(filename)
            )
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot read {filename}: {error}") from error


def _items(
    data: dict, key: str, where: str, allowed: Sequence[str], at_most: int
) -> list[tuple[dict, str]]:
    """The objects in the list at ``key``, each with a description for messages."""
    items = _list(data.get(key, []), f"{key} in {where}")
    if len(items) > at_most:
        raise ValueError(f"{where} has more than {at_most} {key}")
    labels = [f"item {number} of {key} in {where}" for number in range(1, len(items) + 1)]
    return [
        (_object(item, label, allowed), label) for item, label in zip(items, labels, strict=False)
    ]


def _optional(item: dict, key: str, where: str, default: str = "") -> str:
    return _optional_text(item, key, where, _SENTENCE_CHARS) if key in item else default


def _new_id(item: dict, where: str, known: Iterable[str]) -> str:
    value = _text(item.get("id"), f"id of {where}", _SENTENCE_CHARS)
    if value in known:
        raise ValueError(f"{where} repeats the id {value!r}")
    return value


def _ends(item: dict, where: str, known: Iterable[str]) -> tuple[str, str]:
    """The ids of the two different nodes that an edge connects."""
    source, target = item.get("source"), item.get("target")
    if not isinstance(source, str) or source not in known:
        raise ValueError(f"source of {where} is an unknown node: {source!r}")
    if not isinstance(target, str) or target not in known:
        raise ValueError(f"target of {where} is an unknown node: {target!r}")
    if source == target:
        raise ValueError(f"{where} connects {source!r} to itself")
    return source, target


def _from_blueprint(spec: dict) -> ArchitectureDiagram:
    where = ARCH_FILENAME
    zones: dict[str, ArchZone] = {}
    for item, label in _items(spec, "zones", where, ("id", "label"), _MAX_NODES):
        zone_id = _new_id(item, label, zones)
        zones[zone_id] = ArchZone(
            zone_id, _text(item.get("label"), f"label of {label}", _SENTENCE_CHARS)
        )

    nodes: dict[str, ArchNode] = {}
    keys = tuple(ArchNode.__dataclass_fields__)
    for item, label in _items(spec, "nodes", where, keys, _MAX_NODES):
        node_id = _new_id(item, label, nodes)
        zone = _optional(item, "zone", label)
        if zone and zone not in zones:
            raise ValueError(f"zone of {label} is unknown: {zone!r}")
        step = item.get("step", "")
        column = item.get("column")
        if column is not None and (type(column) is not int or not 0 <= column <= _MAX_COLUMN):
            raise ValueError(
                f"column of {label} must be a whole number from 0 to " f"{_MAX_COLUMN}: {column!r}"
            )
        nodes[node_id] = ArchNode(
            id=node_id,
            title=_text(item.get("title"), f"title of {label}", _SENTENCE_CHARS),
            subtitle=_optional(item, "subtitle", label),
            badge=_optional(item, "badge", label, "SVC"),
            kind=_optional(item, "kind", label, "service"),
            zone=zone,
            step=str(step) if type(step) is int else _optional(item, "step", label),
            area=_optional(item, "area", label),
            column=column,
        )
    if not nodes:
        raise ValueError(f"nodes in {where} must not be empty")

    edges = []
    for item, label in _items(
        spec, "edges", where, tuple(ArchEdge.__dataclass_fields__), _MAX_EDGES
    ):
        source, target = _ends(item, label, nodes)
        edges.append(
            ArchEdge(
                source,
                target,
                _optional(item, "label", label),
                _optional(item, "kind", label, "primary"),
            )
        )
    return ArchitectureDiagram(
        tuple(nodes.values()), tuple(edges), tuple(zones.values()), "blueprint"
    )


# -- Automatic diagram -----------------------------------------------------

_LAYER_BADGES = {
    "entrypoint": "ENTRY",
    "controller": "API",
    "service": "SVC",
    "model": "MODEL",
    "storage": "STORE",
}
_ACTORS = {
    "http_route": ("HTTP clients", "HTTP", "route"),
    "cli_entrypoint": ("Command line", "CLI", "entrypoint"),
}


def build_architecture_diagram(
    graph: RepoGraph, system_map: SystemMap, *, arch_spec: dict | None = None
) -> ArchitectureDiagram:
    """The diagram of a blueprint with ``nodes``, or else one of the graph and its map.

    The automatic diagram has at most four columns: where the code is entered, its core,
    the other areas, and what they stand on together with third-party packages. Areas
    that find no room are counted in one box. Every arrow is backed by the graph, but
    only the strongest one into each box is drawn. Raises ``ValueError`` for an invalid
    blueprint.
    """
    if arch_spec is not None and "nodes" in _object(arch_spec, ARCH_FILENAME):
        return _from_blueprint(arch_spec)
    return _automatic(graph, system_map)


def _automatic(graph: RepoGraph, system_map: SystemMap) -> ArchitectureDiagram:
    areas = {area.name: area for area in system_map.areas}
    if not areas:
        return ArchitectureDiagram((), (), ())
    try:
        area_of = (
            _locate_areas(graph, system_map) if all(area.paths for area in system_map.areas) else {}
        )
    except ValueError:  # the map is of another graph, so only the map itself can be used
        area_of = {}
    modules: dict[str, list[Module]] = defaultdict(list)
    for module in graph.modules:
        if module.name in area_of:
            modules[area_of[module.name]].append(module)
    layers = {name: _main_layer(modules[name]) for name in areas}
    imports = {(c.source, c.target): c.imports for c in system_map.connections}
    flows = [flow for flow in graph.flows if flow.module in area_of]

    base = [name for name in areas if name in system_map.foundations or layers[name] == "storage"]
    ranked = [name for name in areas if name not in base]
    if not ranked:  # everything is storage
        base, ranked = [], list(areas)
    entry = _entry_area(
        ranked, system_map, imports, Counter(area_of[flow.module] for flow in flows)
    )
    if system_map.focus in ranked:
        core = system_map.focus
    else:
        # The area that brings the most others together.
        core = max(
            (name for name in ranked if name != entry),
            key=lambda name: (
                sum(source == name for source, _ in imports),
                sum(count for pair, count in imports.items() if name in pair),
                areas[name].line_count,
            ),
        )
    others = [name for name in ranked if name not in (entry, core)]

    nodes: list[ArchNode] = []
    zones: list[ArchZone] = []
    node_of: dict[str, str] = {}  # area to node

    def add(name: str, kind: str, badge: str, column: int, zone: str = "") -> None:
        area = areas[name]
        node_of[name] = f"area:{name}"
        nodes.append(
            ArchNode(
                node_of[name],
                name,
                area.role or _size([area]),
                badge,
                kind,
                zone,
                area=name,
                column=column,
            )
        )

    def add_zone(
        names: list[str], at_most: int, zone: ArchZone, kind: str, badge: str, column: int
    ) -> None:
        if not names:
            return
        zones.append(zone)
        weight = {name: sum(n for pair, n in imports.items() if name in pair) for name in names}
        by_weight = sorted(names, key=lambda name: (-weight[name], name))
        shown = by_weight if len(names) <= at_most else by_weight[: at_most - 1]
        for name in names:
            if name in shown:
                add(name, kind, badge or _LAYER_BADGES.get(layers[name], "AREA"), column, zone.id)
        rest = [name for name in names if name not in shown]
        if rest:
            node_id = f"more:{zone.id}"
            node_of.update(dict.fromkeys(rest, node_id))
            nodes.append(
                ArchNode(
                    node_id,
                    f"{len(rest)} more areas",
                    ", ".join(rest),
                    f"+{len(rest)}",
                    kind,
                    zone.id,
                    column=column,
                )
            )

    edges: list[ArchEdge] = []
    if entry is not None:
        add(entry, "entry", "ENTRY", 0)
    else:
        for kind, (title, badge, noun) in _ACTORS.items():
            count = sum(flow.kind == kind for flow in flows)
            if count:
                nodes.append(
                    ArchNode(
                        f"actor:{kind}", title, _number(count, noun), badge, "external", column=0
                    )
                )
    add(core, "focal", "CORE", 1)
    add_zone(others, _MAX_SUBSYSTEMS, ArchZone("subsystems", "Subsystems"), "service", "", 2)
    add_zone(base, _MAX_FOUNDATIONS, ArchZone("foundations", "Foundations"), "store", "", 3)

    if entry is None:
        for kind, (_, _, noun) in _ACTORS.items():
            entered = Counter(node_of[area_of[flow.module]] for flow in flows if flow.kind == kind)
            # The areas that are entered most often, the first ones on a tie.
            edges += [
                ArchEdge(f"actor:{kind}", target, _number(count, noun))
                for target, count in entered.most_common(2)
            ]

    between: Counter[tuple[str, str]] = Counter()
    for (source, target), count in imports.items():
        if node_of[source] != node_of[target]:
            between[node_of[source], node_of[target]] += count
    edges += [
        ArchEdge(source, target, _number(count, "import"))
        for (source, target), count in _strongest(between, nodes)
    ]

    if modules:
        externals = _externals(graph, modules)
        if externals:
            zones.append(ArchZone("external", "Third-party packages"))
        for title, _names, users in externals:
            node_id = f"package:{title}"
            told = f"Imported by {_number(users.total(), 'file')}"
            nodes.append(ArchNode(node_id, title, told, "EXT", "external", "external", column=3))
            area, count = min(users.items(), key=lambda item: (-item[1], item[0]))
            edges.append(ArchEdge(node_of[area], node_id, _number(count, "file"), "secondary"))

    # A step is a column, as nothing says in which order the areas of one column run.
    first = min(node.column for node in nodes if node.column is not None)
    nodes = [
        (
            node
            if node.kind == "external" or node.column is None
            else ArchNode(**{**vars(node), "step": f"{node.column - first + 1:02d}"})
        )
        for node in nodes
    ]
    return ArchitectureDiagram(tuple(nodes), tuple(edges), tuple(zones))


def _size(areas: Iterable) -> str:
    areas = list(areas)
    return (
        f"{_number(sum(a.file_count for a in areas), 'file')}, "
        f"{_number(sum(a.line_count for a in areas), 'line')}"
    )


def _main_layer(modules: list[Module]) -> str:
    """The layer of more than half of ``modules``, not counting ``__init__.py`` files."""
    layers = Counter(
        module.layer for module in modules if module.path.rpartition("/")[2] != "__init__.py"
    )
    layer, count = max(layers.items(), key=lambda item: item[1], default=("other", 0))
    return layer if 2 * count > layers.total() else "other"


def _entry_area(
    ranked: list[str],
    system_map: SystemMap,
    imports: dict[tuple[str, str], int],
    flows: Counter[str],
) -> str | None:
    """The area where the code is entered, unless it is the only one or the focus."""
    if len(ranked) < 2:
        return None
    candidates = [name for name in ranked if name != system_map.focus]
    if _ENTRY_POINTS in candidates:
        return _ENTRY_POINTS
    entered = [name for name in candidates if flows[name]]
    if entered:
        return max(entered, key=lambda name: flows[name])
    if flows:
        return None
    # Without entrypoints, an area that uses others and that none of them uses.
    sources, targets = {s for s, _ in imports}, {t for _, t in imports}
    return next((name for name in candidates if name in sources - targets), None)


def _strongest(
    between: Counter[tuple[str, str]], nodes: list[ArchNode]
) -> list[tuple[tuple[str, str], int]]:
    """The strongest connection into each node, and one for each node without any."""
    columns = {node.id: node.column for node in nodes}
    kept: dict[tuple[str, str], int] = {}

    col_of: dict[str, int] = {name: col for name, col in columns.items() if col is not None}

    def keep(pairs: list[tuple[str, str]]) -> None:
        if pairs:
            # One from the column before is the easiest to follow.
            best = min(
                pairs,
                key=lambda pair: (col_of[pair[1]] - col_of[pair[0]] != 1, -between[pair], pair),
            )
            kept[best] = between[best]

    for name in col_of:
        keep([pair for pair in between if pair[1] == name and col_of[pair[0]] < col_of[name]])
    for name in col_of:
        if not any(name in pair for pair in kept):
            keep([pair for pair in between if name in pair])
    return list(kept.items())


def _externals(
    graph: RepoGraph, modules: dict[str, list[Module]]
) -> list[tuple[str, list[str], Counter[str]]]:
    """Title, packages and the number of files in each area that import them."""
    own = {module.name.partition(".")[0] for module in graph.modules}
    users: dict[str, set[tuple[str, str]]] = defaultdict(set)  # package to area and file
    for area, members in modules.items():
        for module in members:
            if _is_test(module.path):
                continue
            for package in module.external_imports:
                if package not in sys.stdlib_module_names and package not in own:
                    users[package].add((area, module.path))
    names = sorted(users, key=lambda package: (-len(users[package]), package))
    shown = names if len(names) <= _MAX_EXTERNALS else names[: _MAX_EXTERNALS - 1]
    groups = [(name, [name]) for name in shown]
    if len(shown) < len(names):
        rest = names[len(shown) :]
        groups.append((f"{len(rest)} more packages", rest))
    return [
        (
            title,
            members,
            Counter(area for area, _ in set().union(*(users[name] for name in members))),
        )
        for title, members in groups
    ]


# -- Drawing, shared with flow_view ----------------------------------------

Point = tuple[float, float]

_HEAD_LENGTH, _HEAD_HALF = 8, 4
_PILL_HEIGHT = 16
_MIN_WIDTH = 1200  # so that a small diagram is not blown up

_BASE_CSS = """
.canvas-card { background: var(--paper); color: var(--ink); border: 1px solid var(--rule);
  font: 13px/20px var(--font-body); }
.canvas-card .diagram-svg { display: block; width: 100%; height: auto; }
.canvas-card text { font-family: var(--font-body); fill: var(--ink); }
.canvas-card .d-title { font-size: 15px; font-weight: 600; }
.canvas-card .d-sub { font-size: 12px; fill: var(--muted); }
.canvas-card .d-mono { font: 11px var(--font-mono); fill: var(--muted); }
.canvas-card .d-box { fill: var(--surface); stroke: var(--rule-solid); stroke-width: 1.25; }
.canvas-card .d-focal .d-box { fill: var(--focus); stroke: var(--focus-edge);
  stroke-width: 2; }
.canvas-card .d-focal text { fill: var(--ink); }
.canvas-card .d-pill { fill: var(--paper); stroke: var(--rule-solid); stroke-width: 1; }
.canvas-card .d-line { fill: none; stroke: var(--structure); stroke-width: 1.5; }
.canvas-card .d-head { fill: var(--structure); }
.canvas-card .d-strong .d-line { stroke-width: 2.25; }
.canvas-card .d-dashed .d-line { stroke-dasharray: 5 4; }
.canvas-card .d-change .d-line { stroke: var(--change); }
.canvas-card .d-change .d-head { fill: var(--change); }
.canvas-card .d-danger .d-line { stroke: var(--danger); }
.canvas-card .d-danger .d-head { fill: var(--danger); }
.canvas-card [data-area] { cursor: pointer; }
.canvas-card [data-area]:hover .d-box { stroke: var(--accent); }
.canvas-card [data-area]:focus { outline: none; }
.canvas-card [data-area]:focus-visible .d-box { stroke: var(--accent); stroke-width: 3; }
.canvas-card .legend-bar { display: flex; flex-wrap: nowrap; gap: 20px; overflow-x: auto;
  padding: 10px 24px; border-top: 1px solid var(--rule); white-space: nowrap;
  color: var(--muted); font-size: 12px; }
.canvas-card .legend-bar b { font: 600 11px/20px var(--font-mono); letter-spacing: 0.08em;
  text-transform: uppercase; color: var(--ink); }
.canvas-card .legend-bar span { display: inline-flex; align-items: center; gap: 6px; }
.canvas-card .legend-bar svg { flex: none; }
"""


def _num(value: float) -> str:
    return f"{value:.1f}".removesuffix(".0")


def _fit(text: str, width: float, size: float) -> str:
    """``text`` as escaped markup, shortened to ``width`` in the body font."""
    return html.escape(_shorten(_clean(text), lambda t: _text_width(t, size) <= width, 1))


def _fit_mono(text: str, width: float) -> str:
    """``text`` for the 11px mono font, shortened to ``width`` but not yet escaped."""
    return _shorten(_clean(text), lambda t: _mono_width(t) * 11 / 12 <= width, 1)


def _pill_width(text: str) -> int:
    """The width of the pill of a label that is already shortened; 0 without a label."""
    return int(_mono_width(text) * 11 / 12) + 14 if text else 0


def _pill(text: str, x: float, y: float) -> str:
    """A label with its center at ``x`` and ``y``."""
    if not text:
        return ""
    width = _pill_width(text)
    return (
        f'<rect class="d-pill" x="{_num(x - width / 2)}" y="{_num(y - _PILL_HEIGHT / 2)}" '
        f'width="{width}" height="{_PILL_HEIGHT}" rx="{_PILL_HEIGHT // 2}"/>'
        f'<text class="d-mono" x="{_num(x)}" y="{_num(y + 4)}" text-anchor="middle">'
        f"{html.escape(text)}</text>"
    )


def _arrow(points: Sequence[Point]) -> str:
    """A line of level and upright parts through ``points``, with its arrowhead."""
    corners: list[Point] = []
    for point in points:
        if corners and point == corners[-1]:
            continue
        if len(corners) > 1 and any(
            corners[-2][axis] == corners[-1][axis] == point[axis] for axis in (0, 1)
        ):
            corners.pop()
        corners.append(point)
    (before_x, before_y), (x, y) = corners[-2:]
    dx = (x > before_x) - (x < before_x)
    dy = (y > before_y) - (y < before_y)
    back = (x - dx * _HEAD_LENGTH, y - dy * _HEAD_LENGTH)
    head = (
        (x, y),
        (back[0] - dy * _HEAD_HALF, back[1] - dx * _HEAD_HALF),
        (back[0] + dy * _HEAD_HALF, back[1] + dx * _HEAD_HALF),
    )
    # The line stops where the arrowhead begins, or it would show beside the tip.
    path, tip = (
        "L".join(f"{_num(a)} {_num(b)}" for a, b in part) for part in ((*corners[:-1], back), head)
    )
    return f'<path class="d-line" d="M{path}"/><path class="d-head" d="M{tip}z"/>'


def _open_node(style: str, name: str, area: str) -> str:
    """The start of a node's group, which is a button if it leads to an area."""
    click = (
        f' data-area="{html.escape(area)}" tabindex="0" role="button" '
        f'aria-label="{_escape(name)}"'
        if area.strip()
        else ""
    )
    return f'<g class="{style}"{click}><title>{_escape(name)}</title>'


def _line_swatch(style: str, text: str) -> str:
    return (
        f'<span><svg class="{style}" width="28" height="12" aria-hidden="true">'
        f"{_arrow([(0, 6), (28, 6)])}</svg>{html.escape(text)}</span>"
    )


def _shape_swatch(style: str, shape: str, text: str) -> str:
    return (
        f'<span><svg class="{style}" width="24" height="14" aria-hidden="true">'
        f"{shape}</svg>{html.escape(text)}</span>"
    )


def _panel(
    css: str,
    name: str,
    width: float,
    height: float,
    parts: Iterable[str],
    legend: str,
    swatches: Iterable[str],
) -> str:
    """The card around a drawing of ``width`` and ``height``, which is centered in it."""
    view = max(width, _MIN_WIDTH)
    left = -(view - width) / 2
    return "\n".join(
        [
            '<div class="canvas-card">',
            f"<style>{_BASE_CSS}{css}</style>",
            f'<svg class="diagram-svg" viewBox="{_num(left)} 0 {_num(view)} {_num(height)}" '
            f'role="group" aria-label="{html.escape(name)}">',
            *(part for part in parts if part),
            "</svg>",
            f'<div class="legend-bar"><b>{html.escape(legend)}</b>{"".join(swatches)}</div>',
            "</div>",
        ]
    )


# -- Layout ----------------------------------------------------------------

_MARGIN = 40
_NODE_WIDTH, _NODE_HEIGHT = 208, 88
_ROW_GAP, _LINKED_ROW_GAP = 24, 60  # the latter has an arrow with a label in it
_BAND_GAP = 28
_ZONE_SIDE, _ZONE_TOP, _ZONE_BOTTOM = 16, 32, 16
_PORT_GAP = 20  # between two lines at one side of a node, so that their pills fit
_NUDGE = 8
_LANE = 12
_BEFORE_LANES, _AFTER_PILLS = 28, 32
_MIN_GAP = 88
_PILL_TEXT = 144
_PAIR_OFFSET, _PAIR_TEXT = 60, 108  # of two lines side by side between two boxes


@dataclass
class _Box:
    node: ArchNode
    column: int
    height: int = _NODE_HEIGHT
    x: float = 0
    y: float = 0
    left: list[_Route] = field(default_factory=list)  # lines at this side
    right: list[_Route] = field(default_factory=list)

    @property
    def center(self) -> float:
        return self.y + self.height / 2


@dataclass(eq=False)
class _Route:
    edge: ArchEdge
    source: _Box
    target: _Box
    label: str
    upright: int | None = None  # offset from the center, if it links two boxes of a stack
    start: float = 0  # y where it leaves
    end: float = 0  # y where it arrives
    track: float | None = None  # y below the columns, if it has to go around them
    lanes: dict[int, float] = field(default_factory=dict)  # gap to x

    @property
    def around(self) -> bool:
        return abs(self.target.column - self.source.column) != 1

    @property
    def back(self) -> bool:
        return self.target.column < self.source.column

    @property
    def ends(self) -> tuple[_Box, _Box]:
        """The box that it touches on its right side, and the one on its left side."""
        return (self.target, self.source) if self.back else (self.source, self.target)

    def heights(self, gap: int) -> tuple[float | None, float | None]:
        """The y at the box on the left of a gap and at the one on its right, if any."""
        left, right = self.ends
        out, into = (self.end, self.start) if self.back else (self.start, self.end)
        return (out if left.column + 1 == gap else None, into if right.column == gap else None)


def _columns(diagram: ArchitectureDiagram) -> dict[str, int]:
    """The column of each node, without empty ones in between."""
    given = {node.id: node.column for node in diagram.nodes if node.column is not None}
    columns = {node.id: given.get(node.id, 0) for node in diagram.nodes}
    last = max(_LAST_COLUMN, *given.values()) if given else _LAST_COLUMN
    forward = _without_cycles(list(columns), [(e.source, e.target) for e in diagram.edges])
    has_out = {source for source, _ in forward}
    has_in = {target for _, target in forward}
    for _ in range(last):
        for source, target in forward:
            if target not in given:
                columns[target] = max(columns[target], min(columns[source] + 1, last))
    for node in diagram.nodes:
        if node.id not in given and node.id in has_in and node.id not in has_out:
            if node.kind in ("store", "external"):
                columns[node.id] = max(
                    columns[node.id], min(last, max(columns.values(), default=0))
                )
    places = {column: index for index, column in enumerate(sorted(set(columns.values())))}
    return {name: places[column] for name, column in columns.items()}


def _without_cycles(names: list[str], pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """``pairs`` without those that lead back to where a walk through them came from."""
    following: dict[str, list[str]] = {name: [] for name in names}
    for source, target in pairs:
        if source in following and target in following:
            following[source].append(target)
    entered = {target for _, target in pairs}
    kept, state = [], dict.fromkeys(names, "new")
    for root in sorted(names, key=lambda name: name in entered):
        if state[root] != "new":
            continue
        state[root] = "open"
        stack = [(root, iter(following[root]))]
        while stack:
            name, targets = stack[-1]
            nxt = next(targets, None)
            if nxt is None:
                state[name] = "done"
                stack.pop()
            elif state[nxt] != "open":
                kept.append((name, nxt))
                if state[nxt] == "new":
                    state[nxt] = "open"
                    stack.append((nxt, iter(following[nxt])))
    return kept


@dataclass
class _Layout:
    width: float
    height: float
    boxes: list[_Box]
    routes: list[_Route]
    frames: list[tuple[str, float, float, float, float]]  # label, x, y, width, height


def _place(diagram: ArchitectureDiagram) -> _Layout:
    columns = _columns(diagram)
    boxes = {node.id: _Box(node, columns[node.id]) for node in diagram.nodes}
    count = max(columns.values()) + 1

    # Boxes of one zone and column stand in one stack.
    stacks: dict[tuple[str, int], list[_Box]] = defaultdict(list)
    for box in boxes.values():
        stacks[box.node.zone, box.column].append(box)
    routes = _routes(diagram, boxes, stacks)
    for box in boxes.values():
        ports = max(len(box.left), len(box.right))
        box.height = max(_NODE_HEIGHT, ports * _PORT_GAP + 16)

    linked = {
        frozenset((r.source.node.id, r.target.node.id)) for r in routes if r.upright is not None
    }
    frames, height = _stack(stacks, linked, count)
    _set_ports(routes, boxes.values())

    # A gap before each column, and one after the last.
    turning: list[list[_Route]] = [[] for _ in range(count + 1)]
    for route in routes:
        if route.upright is None:
            left, right = route.ends
            turning[left.column + 1].append(route)
            if route.around:
                turning[right.column].append(route)
    around = [route for route in routes if route.upright is None and route.around]
    for index, route in enumerate(around):
        route.track = height + 24 + index * _LANE
    if around and around[-1].track is not None:
        height = around[-1].track

    x: float = _MARGIN
    for gap, lines in enumerate(turning):
        lines = _lane_order(gap, lines)
        for index, route in enumerate(lines):
            route.lanes[gap] = x + _BEFORE_LANES + index * _LANE
        if lines or 0 < gap < count:
            pills = max((_pill_width(r.label) for r in lines if r.ends[1].column == gap), default=0)
            needed = _BEFORE_LANES + len(lines) * _LANE + pills + _AFTER_PILLS
            x += max(_MIN_GAP, needed) if gap < count else _BEFORE_LANES + len(lines) * _LANE
        if gap < count:
            for box in boxes.values():
                if box.column == gap:
                    box.x = x
            x += _NODE_WIDTH

    drawn = []
    labels = {zone.id: zone.label for zone in diagram.zones}
    for zone, top, bottom in frames:
        members = [box.x for box in boxes.values() if box.node.zone == zone]
        drawn.append(
            (
                labels.get(zone, zone),
                min(members) - _ZONE_SIDE,
                top,
                max(members) - min(members) + _NODE_WIDTH + 2 * _ZONE_SIDE,
                bottom - top,
            )
        )
    return _Layout(x + _MARGIN, height + _MARGIN, list(boxes.values()), routes, drawn)


def _routes(
    diagram: ArchitectureDiagram, boxes: dict[str, _Box], stacks: dict[tuple[str, int], list[_Box]]
) -> list[_Route]:
    routes = []
    upright: Counter[frozenset[str]] = Counter()
    pairs = Counter(frozenset((edge.source, edge.target)) for edge in diagram.edges)
    for edge in diagram.edges:
        if edge.source not in boxes or edge.target not in boxes or edge.source == edge.target:
            continue
        source, target = boxes[edge.source], boxes[edge.target]
        pair = frozenset((edge.source, edge.target))
        stack = stacks[source.node.zone, source.column]
        if (
            target in stack
            and abs(stack.index(source) - stack.index(target)) == 1
            and upright[pair] < 2
        ):
            single = pairs[pair] == 1
            offset = 0 if single else (-_PAIR_OFFSET, _PAIR_OFFSET)[upright[pair]]
            upright[pair] += 1
            label = _fit_mono(edge.label, _PILL_TEXT if single else _PAIR_TEXT)
            routes.append(_Route(edge, source, target, label, offset))
            continue
        route = _Route(edge, source, target, _fit_mono(edge.label, _PILL_TEXT))
        left, right = route.ends
        left.right.append(route)
        right.left.append(route)
        routes.append(route)
    return routes


def _stack(
    stacks: dict[tuple[str, int], list[_Box]], linked: set[frozenset[str]], count: int
) -> tuple[list[tuple[str, float, float]], float]:
    """Set the y of every box. Returns zone, top and bottom of each frame, and the bottom.

    Columns that share a zone have to agree on where it is, so they are placed together:
    each zone, and the boxes without one, gets a band of its own across all of them.
    """
    spans: dict[str, list[int]] = defaultdict(list)
    for zone, column in stacks:
        if zone:
            spans[zone].append(column)
    joined = [
        any(min(span) < column <= max(span) for span in spans.values()) for column in range(count)
    ]
    groups: list[list[int]] = []
    for column in range(count):
        if joined[column]:
            groups[-1].append(column)
        else:
            groups.append([column])

    def gaps(stack: list[_Box]) -> list[int]:
        return [
            _LINKED_ROW_GAP if frozenset((a.node.id, b.node.id)) in linked else _ROW_GAP
            for a, b in zip(stack, stack[1:], strict=False)
        ]

    def length(stack: list[_Box]) -> int:
        return sum(box.height for box in stack) + sum(gaps(stack))

    placed = []  # height of a group, and its bands
    for group in groups:
        bands = [
            (zone, [stacks[zone, column] for column in group if (zone, column) in stacks])
            for zone in dict.fromkeys(z for z, column in stacks if column in group)
        ]
        sizes = [
            max(map(length, members)) + (_ZONE_TOP + _ZONE_BOTTOM if zone else 0)
            for zone, members in bands
        ]
        placed.append((sum(sizes) + _BAND_GAP * (len(sizes) - 1), bands, sizes))

    tallest = max(size for size, _, _ in placed)
    frames = []
    for size, bands, sizes in placed:
        y = _MARGIN + (tallest - size) / 2
        for (zone, members), band in zip(bands, sizes, strict=False):
            if zone:
                frames.append((zone, y, y + band))
            top = y + (_ZONE_TOP if zone else 0)
            inner = band - (_ZONE_TOP + _ZONE_BOTTOM if zone else 0)
            for stack in members:
                box_y = top + (inner - length(stack)) / 2
                for box, gap in zip(stack, [*gaps(stack), 0], strict=False):
                    box.y = box_y
                    box_y += box.height + gap
            y += band + _BAND_GAP
    return frames, _MARGIN + tallest


def _set_ports(routes: list[_Route], boxes: Iterable[_Box]) -> None:
    """Spread the lines at each side of a box in the order of where they lead."""
    for box in boxes:
        box.left.sort(key=lambda r: (r.around, r.ends[0].center))
        box.right.sort(key=lambda r: (r.around, r.ends[1].center))
        for side, back_leaves in ((box.left, True), (box.right, False)):
            for index, route in enumerate(side):
                y = box.center + (index - (len(side) - 1) / 2) * _PORT_GAP
                if route.back == back_leaves:
                    route.start = y
                else:
                    route.end = y


def _lane_order(gap: int, routes: list[_Route]) -> list[_Route]:
    """Order the lanes of a gap from left to right, so that no two lines share a part.

    Where one line is at a box on the left at the height at which another is at one on the
    right, the first needs the lane further left. If two lines ask that of each other, one
    moves a bit lower on the left.
    """

    def on_left(route: _Route) -> float | None:
        return route.heights(gap)[0]

    def on_right(route: _Route) -> float | None:
        return route.heights(gap)[1]

    def key(route: _Route) -> tuple:
        # From left to right, whichever way the arrow points. Lines down: the lowest turns
        # first. Lines up: the highest does.
        pts = [route.track if y is None else y for y in route.heights(gap)]
        start = 0.0 if pts[0] is None else pts[0]
        end = 0.0 if pts[1] is None else pts[1]
        return (end > start, -start if end > start else start)

    waiting = sorted(routes, key=key)
    ordered: list[_Route] = []
    nudged: set[int] = set()
    while waiting:
        free = [
            route
            for route in waiting
            if on_right(route) is None
            or not any(on_left(other) == on_right(route) for other in waiting if other is not route)
        ]
        if free:
            ordered.append(free[0])
            waiting.remove(free[0])
            continue
        stuck = next((r for r in waiting if on_left(r) is not None and id(r) not in nudged), None)
        if stuck is None:
            return ordered + waiting
        nudged.add(id(stuck))
        if stuck.back:
            stuck.end += _NUDGE
        else:
            stuck.start += _NUDGE
    return ordered


# -- Panel -----------------------------------------------------------------

# Class and legend for each kind of node and edge.
_NODE_STYLES = {
    "focal": ("d-focal", "Core"),
    "service": ("a-service", "Part of the system"),
    "entry": ("a-entry", "Entry"),
    "store": ("a-store", "Foundation or store"),
    "external": ("a-external", "Outside the repository"),
}
_NODE_ALIASES = {
    "core": "focal",
    "focus": "focal",
    "entrypoint": "entry",
    "foundation": "store",
    "storage": "store",
    "database": "store",
    "actor": "external",
}
_EDGE_STYLES = {
    "primary": ("d-primary", "Leads to"),
    "secondary": ("d-dashed", "Secondary"),
    "async": ("d-dashed d-change", "Asynchronous"),
    "change": ("d-change", "Change"),
    "danger": ("d-danger", "Risk"),
}
_AUTOMATIC_EDGES = {"primary": "Strongest use of each part", "secondary": "Main user of a package"}

_CSS = """
.canvas-card .a-zone { fill: var(--paper-alt); stroke: var(--rule-solid); stroke-width: 1;
  stroke-dasharray: 3 4; }
.canvas-card .a-zone-label { font: 600 11px var(--font-mono); letter-spacing: 0.08em;
  fill: var(--muted); }
.canvas-card .a-badge { fill: var(--paper); stroke: var(--rule-solid); stroke-width: 1; }
.canvas-card .a-entry .d-box { stroke: var(--ink); }
.canvas-card .a-store .d-box { fill: var(--paper-alt); stroke: var(--structure); }
.canvas-card .a-external .d-box { fill: var(--paper); stroke: var(--structure);
  stroke-dasharray: 5 4; }
"""


def _node_kind(node: ArchNode) -> str:
    kind = _NODE_ALIASES.get(node.kind, node.kind)
    return kind if kind in _NODE_STYLES else "service"


def _edge_kind(edge: ArchEdge) -> str:
    return edge.kind if edge.kind in _EDGE_STYLES else "primary"


def render_architecture_panel(diagram: ArchitectureDiagram) -> str:
    """``diagram`` as an HTML fragment with its own style sheet.

    It needs the CSS variables of a profile, see ``design.render_tokens_css``. A node of
    the repository with an area has its name in ``data-area``, as the cards of the map do.
    """
    if not diagram.nodes:
        return _panel(
            _CSS,
            "Architecture",
            _MIN_WIDTH,
            120,
            [
                '<text class="d-sub" x="600" y="64" text-anchor="middle">'
                "No Python files to show.</text>"
            ],
            "Legend",
            (),
        )
    layout = _place(diagram)
    parts = []
    for label, x, y, width, height in layout.frames:
        parts.append(
            f'<rect class="a-zone" x="{_num(x)}" y="{_num(y)}" width="{_num(width)}" '
            f'height="{_num(height)}" rx="4"/><text class="a-zone-label" '
            f'x="{_num(x + _ZONE_SIDE)}" y="{_num(y + 20)}">'
            f"{html.escape(_fit_mono(label.upper(), _NODE_WIDTH * 0.85))}</text>"
        )
    parts += map(_route_svg, layout.routes)
    parts += map(_box_svg, layout.boxes)

    node_kinds = {_node_kind(node) for node in diagram.nodes}
    edge_kinds = {_edge_kind(route.edge) for route in layout.routes}
    swatches = [
        _shape_swatch(
            style, '<rect class="d-box" x="1" y="1" width="22" height="12" rx="2"/>', text
        )
        for kind, (style, text) in _NODE_STYLES.items()
        if kind in node_kinds
    ]
    if layout.frames:
        swatches.append(
            _shape_swatch(
                "a-frame",
                '<rect class="a-zone" x="1" y="1" width="22" height="12" rx="2"/>',
                "Zone",
            )
        )
    for kind, (style, text) in _EDGE_STYLES.items():
        if kind in edge_kinds:
            if diagram.source == "automatic":
                text = _AUTOMATIC_EDGES.get(kind, text)
            swatches.append(_line_swatch(style, text))
    # Wider than it is high, however many boxes stand in one column.
    height = layout.height
    shift = max(0, height * 1.25 - layout.width) / 2
    if shift:
        parts = [f'<g transform="translate({_num(shift)} 0)">', *parts, "</g>"]
    return _panel(_CSS, "Architecture", layout.width + 2 * shift, height, parts, "Legend", swatches)


def _route_svg(route: _Route) -> str:
    source, target = route.source, route.target
    if route.upright is not None:
        x = source.x + _NODE_WIDTH / 2 + route.upright
        down = target.y > source.y
        points = [
            (x, source.y + source.height if down else source.y),
            (x, target.y if down else target.y + target.height),
        ]
        # Beside the arrowhead, there is a bit more line before the label than after it.
        pill = _pill(route.label, x, (points[0][1] + points[1][1]) / 2 - (4 if down else -4))
    else:
        left, right = route.ends
        out, into = (left.x + _NODE_WIDTH, left.column + 1), (right.x, right.column)
        (start_x, leaves), (end_x, arrives) = (into, out) if route.back else (out, into)
        first, last = route.lanes[leaves], route.lanes[arrives]
        points = [(start_x, route.start), (first, route.start)]
        if route.track is not None:
            points += [(first, route.track), (last, route.track)]
        points += [(last, route.end), (end_x, route.end)]
        # The room for labels is on the right of a gap, where a line back begins.
        pill = _pill(
            route.label,
            right.x - _AFTER_PILLS + 4 - _pill_width(route.label) / 2,
            route.start if route.back else route.end,
        )
    style = _EDGE_STYLES[_edge_kind(route.edge)][0]
    name = f"From {source.node.title} to {target.node.title}"
    if route.edge.label:
        name += f": {route.edge.label}"
    return f'<g class="{style}"><title>{_escape(name)}</title>{_arrow(points)}{pill}</g>'


def _box_svg(box: _Box) -> str:
    node, x, y = box.node, box.x, box.y
    kind = _node_kind(node)
    inner = _NODE_WIDTH - 28
    top = y + (box.height - _NODE_HEIGHT) / 2  # of the text
    name = ": ".join(text for text in (node.title, node.subtitle) if text)
    parts = [
        _open_node(_NODE_STYLES[kind][0], name, "" if kind == "external" else node.area),
        f'<rect class="d-box" x="{_num(x)}" y="{_num(y)}" width="{_NODE_WIDTH}" '
        f'height="{box.height}" rx="4"/>',
    ]
    badge = _fit_mono(node.badge, 100)
    if badge:
        width = _pill_width(badge)
        parts.append(
            f'<rect class="a-badge" x="{_num(x + 14)}" y="{_num(top + 12)}" width="{width}" '
            f'height="16" rx="2"/><text class="d-mono" x="{_num(x + 14 + width / 2)}" '
            f'y="{_num(top + 24)}" text-anchor="middle">{html.escape(badge)}</text>'
        )
    if node.step:
        parts.append(
            f'<text class="d-mono" x="{_num(x + _NODE_WIDTH - 14)}" '
            f'y="{_num(top + 24)}" text-anchor="end">'
            f"{html.escape(_fit_mono(node.step, 56))}</text>"
        )
    parts.append(
        f'<text class="d-title" x="{_num(x + 14)}" y="{_num(top + 51)}">'
        f"{_fit(node.title, inner, 15)}</text>"
    )
    if node.subtitle:
        parts.append(
            f'<text class="d-sub" x="{_num(x + 14)}" y="{_num(top + 71)}">'
            f"{_fit(node.subtitle, inner, 12)}</text>"
        )
    return "".join([*parts, "</g>"])
