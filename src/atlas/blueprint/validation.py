"""Check a blueprint against the code that it describes.

Errors are what is wrong, not backed by the code or left unexplained. Warnings are what makes
a diagram hard to read or incomplete, and count with ``strict``. Advice never counts.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from atlas.analysis.analyzer import analyze_repo
from atlas.analysis.models import RepoGraph
from atlas.analysis.system_map import _OTHER, SystemMap, load_map_files
from atlas.blueprint.spec import (
    ARCH_EDGE_KINDS,
    ARCH_FILENAME,
    ARCH_NODE_KINDS,
    DIAGRAM_KEYS,
    LABEL_LIMITS,
    UNDRAWN_DIAGRAM_KEYS,
    ArchEdge,
    ArchitectureDiagram,
    ArchNode,
    BlueprintNotes,
    DbSchemaDiagram,
    FlowchartDiagram,
    FlowEdge,
    FlowNode,
    FlowPath,
    SequenceDiagram,
    StateMachineDiagram,
    architecture_from_blueprint,
    can_be_bypassed,
    data_model_from_blueprint,
    db_schema_from_blueprint,
    flow_from_blueprint,
    layers_from_blueprint,
    notes_from_blueprint,
    paths_from_blueprint,
    sequence_from_blueprint,
    service_blueprint_from_blueprint,
    state_machine_from_blueprint,
    swimlane_from_blueprint,
)
from atlas.common.checks import as_object
from atlas.common.files import check_repo_location, is_reparse_point, read_repo_json
from atlas.output import arch_view
from atlas.project.content import mapped_repo, original_names, renamed_links
from atlas.project.session import AtlasSession

_LEVELS = ("error", "warning", "advice")
_GATE_BADGES = {"GATE", "REVIEW"}
# The words that make the label of an edge a verdict; any other label only says what is passed on.
_VERDICT_WORDS = frozenset(
    "abort aborted accept accepted accepts allow allowed allows approval approve approved approves "
    "block blocked blocks decision denied denies deny fail failed fails failure invalid no ok pass "
    "passed passes refuse refused refuses reject rejected rejection rejects retry revise rework "
    "stop stopped valid verdict yes".split()
)
_MAJOR_SHARE = 10  # a major area has more than one line in this many
_BOX_SHARE = 30  # percent of the mapped lines that one box may stand for
_UNDECLARED = "undeclared-omissions"
_FLOW = f"the flow in {ARCH_FILENAME}"

_Edges = Sequence[ArchEdge] | Sequence[FlowEdge]


@dataclass(frozen=True)
class ArchValidationIssue:
    level: str  # error | warning | advice
    rule: str
    message: str

    def __post_init__(self) -> None:
        if self.level not in _LEVELS:
            raise ValueError(f"unknown level {self.level!r}; valid: {', '.join(_LEVELS)}")

    def to_dict(self) -> dict:
        """Return a fresh, JSON-serializable dict."""
        return asdict(self)


@dataclass(frozen=True)
class ArchValidationResult:
    valid: bool
    errors: tuple[ArchValidationIssue, ...]
    warnings: tuple[ArchValidationIssue, ...]
    advice: tuple[ArchValidationIssue, ...] = ()  # never makes a blueprint invalid

    def to_dict(self) -> dict:
        """Return a fresh, JSON-serializable dict (tuples become lists)."""
        return {
            "valid": self.valid,
            "errors": [issue.to_dict() for issue in self.errors],
            "warnings": [issue.to_dict() for issue in self.warnings],
            "advice": [issue.to_dict() for issue in self.advice],
        }


def validate_arch_spec(
    repo_root: Path,
    spec: dict | None = None,
    *,
    arch_path: Path | None = None,
    strict: bool = False,
    session: AtlasSession | None = None,
    session_names: bool = False,
    graph: RepoGraph | None = None,
    require_omissions: bool = False,
) -> ArchValidationResult:
    """Check a blueprint against the repository that it describes.

    The blueprint is ``spec``, else the file at ``arch_path``, else the repository's
    ``.atlas-arch.json``. Whatever is wrong with it is an issue in the result; with
    ``strict``, warnings make it invalid too, but advice never does. A blueprint that does not
    say what it leaves out gets a warning, or an error with ``require_omissions``. Without
    ``nodes`` or without a ``flow``, only the other diagram is checked, but a blueprint without
    ``nodes`` leaves every major area unmapped. The overrides of ``session`` apply as in
    ``build_atlas``: what it excludes does not count, and the issues call the areas by the names
    that it gives them. A name in the blueprint that is one area's own and also given to another
    means the first, as in ``.atlas-arch.json``; with ``session_names``, it means the second.
    Raises ``ValueError`` for an invalid areas or story file and ``OSError`` if the repository
    cannot be read.
    """
    issues = list(_issues(Path(repo_root), spec, arch_path, session, session_names, graph))
    if require_omissions:
        issues = [
            replace(issue, level="error") if issue.rule == _UNDECLARED else issue
            for issue in issues
        ]
    errors, warnings, advice = (
        tuple(issue for issue in issues if issue.level == level) for level in _LEVELS
    )
    return ArchValidationResult(not errors and not (strict and warnings), errors, warnings, advice)


def _error(rule: str, message: str) -> ArchValidationIssue:
    return ArchValidationIssue("error", rule, message)


def _warning(rule: str, message: str) -> ArchValidationIssue:
    return ArchValidationIssue("warning", rule, message)


def _advice(rule: str, message: str) -> ArchValidationIssue:
    return ArchValidationIssue("advice", rule, message)


def _issues(
    root: Path,
    spec: dict | None,
    arch_path: Path | None,
    session: AtlasSession | None,
    session_names: bool,
    graph: RepoGraph | None = None,
) -> Iterator[ArchValidationIssue]:
    raw = analyze_repo(root) if graph is None else graph
    system_map = mapped_repo(root, raw, session)[1]
    try:
        if spec is None:
            path = root / ARCH_FILENAME if arch_path is None else Path(arch_path)
            if is_reparse_point(path.parent, path.name):
                raise ValueError(f"cannot read {path.name}: it is a link or another reparse point")
            spec = read_repo_json(path.parent, path.name)
            if spec is None:
                yield _error("missing-blueprint", f"there is no blueprint at {path}")
                return
        checked = as_object(spec, ARCH_FILENAME)
        if session is not None:
            if session_names:
                checked = _with_new_names(checked, original_names(session))
            checked = _with_new_names(checked, dict(session.overrides.rename_areas))
    except ValueError as error:
        yield _error("invalid-blueprint", str(error))
        return
    has_content = any(checked.get(key) for key in ("nodes", "edges", "zones", "flow"))
    optional = (*DIAGRAM_KEYS, *UNDRAWN_DIAGRAM_KEYS)
    if not has_content and not any(key in checked for key in optional):
        yield _error("missing-blueprint", f"{ARCH_FILENAME} has neither nodes nor a flow")
        return

    # Both diagrams are built first, so that a mistake in one does not hide the other's.
    architecture = flow = None
    has_architecture = any(key in checked for key in ("nodes", "edges", "zones"))
    if has_architecture:
        try:
            architecture = architecture_from_blueprint(checked)
        except ValueError as error:
            yield _error("schema", str(error))
    if "flow" in checked:
        try:
            described = as_object(checked["flow"], f"flow in {ARCH_FILENAME}")
            flow = flow_from_blueprint(described) if described else None
        except ValueError as error:
            yield _error("schema", str(error))
    if architecture is not None:
        yield from _architecture_issues(architecture, system_map)
        # Nothing can be said about the branches of a flow that could not be read.
        if flow is not None or not checked.get("flow"):
            yield from _gate_flow_issues(architecture, flow)
    elif not has_architecture:
        yield from _unmapped_issues((), system_map)
    if flow is not None:
        yield from _flow_issues(flow, system_map)
        yield from _detail_issues(flow)
    yield from _diagram_issues(checked, system_map)
    try:
        paths = paths_from_blueprint(checked)
    except ValueError as error:
        yield _error("schema", str(error))
    else:
        yield from _path_issues(architecture, flow, paths)
        # Nor can anything be said about the edges of a diagram that could not be read.
        if (architecture is not None or not has_architecture) and (
            flow is not None or not checked.get("flow")
        ):
            yield from _unused_path_issues(architecture, flow, paths)

    try:
        notes = notes_from_blueprint(checked)
    except ValueError as error:
        yield _error("schema", str(error))
        return
    yield from _location_issues(root, notes)
    if architecture is not None:
        yield from _unclear_bypass_issues("node", architecture.nodes)
    for name, chart in _charts(flow):
        yield from _in_chart(name, _unclear_bypass_issues("flow node", chart.nodes))
    if architecture is not None:
        yield from _oversized_issues(architecture, notes, system_map)
    if notes.omitted is None:
        yield _warning(
            _UNDECLARED,
            f"{ARCH_FILENAME} does not say what it leaves out; list each failure, bypass, step, "
            "component or rule that the diagrams do not show in 'omitted', or give an empty list "
            "if nothing is left out",
        )
        return
    # Nothing can be said about the nodes of a diagram that could not be read.
    if architecture is not None or not has_architecture:
        boxes = [node.id for node in architecture.nodes] if architecture else []
        yield from _omission_node_issues("node", boxes, notes)
    if flow is not None or not checked.get("flow"):
        names = [node.id for _, chart in _charts(flow) for node in chart.nodes]
        yield from _omission_node_issues("flow_node", names, notes)
    if architecture is not None:
        yield from _undeclared_gate_issues(architecture)
        # Only an area that nobody named is a catch-all: neither a file nor the session did.
        if load_map_files(root)[0] is None and original_names(session).get(_OTHER) is None:
            yield from _catch_all_issues(architecture, notes, system_map)
    if flow is not None:
        yield from _undeclared_flow_issues(flow, notes)


def _with_new_names(spec: dict, renames: dict[str, str]) -> dict:
    """``spec`` with other names for the areas that it links to, in all of its diagrams."""
    spec = renamed_links(spec, renames) or spec
    for key, items in (
        ("swimlane", "steps"),
        ("sequence", "actors"),
        ("data_model", "entities"),
        ("state_machine", "states"),
        ("layers", "layers"),
    ):
        section = spec.get(key)
        if renames and isinstance(section, dict) and isinstance(section.get(items), list):
            # renamed_links renames the areas of a list of nodes.
            renamed = renamed_links({"nodes": section[items]}, renames) or {}
            spec = {**spec, key: {**section, items: renamed["nodes"]}}
    flow = spec.get("flow")
    if not renames or not isinstance(flow, dict) or not isinstance(flow.get("details"), list):
        return spec
    # A detail chart has its nodes where a blueprint has them.
    details = [renamed_links(chart, renames) for chart in flow["details"]]
    return {**spec, "flow": {**flow, "details": details}}


# -- architecture ----------------------------------------------------------


def _architecture_issues(
    diagram: ArchitectureDiagram, system_map: SystemMap
) -> Iterator[ArchValidationIssue]:
    nodes = {node.id: node for node in diagram.nodes}
    for node in diagram.nodes:
        if node.kind not in ARCH_NODE_KINDS:
            yield _error(
                "schema",
                f"kind of node {node.id!r} is unknown: {node.kind!r}; "
                f"valid: {', '.join(ARCH_NODE_KINDS)}",
            )
    for edge in diagram.edges:
        if edge.kind not in ARCH_EDGE_KINDS:
            yield _error(
                "schema",
                f"kind of edge {_edge_name(edge)} is unknown: {edge.kind!r}; "
                f"valid: {', '.join(ARCH_EDGE_KINDS)}",
            )
    yield from _outcome_issues("edge", diagram.edges)
    yield from _area_issues(
        "node",
        ((node.id, node.area) for node in diagram.nodes if node.kind != "external"),
        system_map,
    )
    yield from _orphan_issues("node", list(nodes), diagram.edges)
    focal = [node.id for node in diagram.nodes if node.kind == "focal"]
    if len(focal) > 1:
        yield _error(
            "multiple-focal", f"only one node may be focal, not {len(focal)}: {_names(focal)}"
        )

    outside = {node.id for node in diagram.nodes if node.kind == "external"}
    for name in nodes:
        enters = any(e.source == name and e.target not in outside for e in diagram.edges)
        returns = any(e.target == name and e.source not in outside for e in diagram.edges)
        if name in outside and enters and not returns:
            yield _warning(
                "missing-return-path",
                f"external node {name!r} leads into the system, but no edge returns "
                "to it; show what it gets back",
            )
    for node in diagram.nodes:
        if _is_gate(node.badge) and not any(
            _is_verdict(edge.label) or node.id in _reachable(edge.target, diagram.edges)
            for edge in diagram.edges
            if edge.source == node.id
        ):
            yield _warning(
                "gate-without-verdict",
                f"{node.badge.strip().upper()} node {node.id!r} has no outgoing edge "
                "with a verdict (such as one edge for PASS and one for REJECTED) or back to an "
                "earlier node",
            )

    yield from _unmapped_issues(diagram.nodes, system_map)
    yield from _backing_issues(diagram, system_map)
    yield from _density_issues(diagram)
    yield from _label_issues(
        "node",
        ((repr(node.id), node) for node in diagram.nodes),
        {
            "title": "node_title",
            "subtitle": "node_subtitle",
            "badge": "node_badge",
            "step": "node_step",
        },
    )
    yield from _label_issues(
        "zone", ((repr(zone.id), zone) for zone in diagram.zones), {"label": "zone_label"}
    )
    yield from _label_issues("edge", _named(diagram.edges), {"label": "edge_label"})


def _backing_issues(
    diagram: ArchitectureDiagram, system_map: SystemMap
) -> Iterator[ArchValidationIssue]:
    """A warning for each edge between two areas that no import connects.

    An import in either direction will do, as results go back the other way, and so will a
    chain of them through areas that the diagram does not show. An ``async`` edge needs none:
    a subprocess, a request, a file or a callback connects parts that do not import each other.
    """
    known = {area.name for area in system_map.areas}
    area_of = {
        node.id: node.area
        for node in diagram.nodes
        if node.kind != "external" and node.area in known
    }
    shown = set(area_of.values())
    imports = [ArchEdge(c.source, c.target) for c in system_map.connections]

    def leads(source: str, target: str) -> bool:
        return target in _reachable(
            source, [edge for edge in imports if edge.source == source or edge.source not in shown]
        )

    for edge in diagram.edges:
        source, target = area_of.get(edge.source), area_of.get(edge.target)
        if edge.kind == "async" or source is None or target is None or source == target:
            continue
        if not leads(source, target) and not leads(target, source):
            yield _warning(
                "unbacked-edge",
                f"edge {_edge_name(edge)} connects the areas {source!r} and "
                f"{target!r}, but neither imports the other; correct or remove it, "
                "lead it through the part that calls both, or give it the kind "
                "'async' if the code hands over at runtime, such as by a subprocess, "
                "a request, a file or a callback",
            )


_MAX_RECOMMENDED_NODES = 12
_MAX_COLUMN_NODES = 4


def _density_issues(diagram: ArchitectureDiagram) -> Iterator[ArchValidationIssue]:
    """Issues of an architecture with too many boxes, too many in one column, or many edges."""
    if len(diagram.nodes) > _MAX_RECOMMENDED_NODES:
        yield _warning(
            "too-many-nodes",
            f"architecture has {len(diagram.nodes)} nodes "
            f"(recommended <= {_MAX_RECOMMENDED_NODES}); "
            "group fine-grained components into logical subsystems and keep step-by-step "
            "detail in flow",
        )
    most_edges = (3 * len(diagram.nodes) + 1) // 2  # 1.5 for each node, rounded up
    if len(diagram.edges) > most_edges:
        yield _advice(
            "too-many-edges",
            f"architecture has {len(diagram.edges)} edges for {len(diagram.nodes)} nodes "
            f"(recommended <= {most_edges}); see whether two of them say the same, but an edge "
            "that shows an approval, a bypass, a failure or a write is never the one to remove",
        )
    placed = arch_view._columns(diagram)
    counts: dict[int, int] = {}
    for col in placed.values():
        counts[col] = counts.get(col, 0) + 1
    for col, count in sorted(counts.items()):
        if count > _MAX_COLUMN_NODES:
            yield _warning(
                "crowded-column",
                f"architecture column {col} stacks {count} nodes "
                f"(recommended <= {_MAX_COLUMN_NODES}); "
                "assign explicit column 0..4 left-to-right so the diagram stays readable",
            )


def _unmapped_issues(
    nodes: Iterable[ArchNode], system_map: SystemMap
) -> Iterator[ArchValidationIssue]:
    """A warning for each major area that no node of the architecture refers to."""
    referenced = {node.area for node in nodes}
    mapped = sum(area.line_count for area in system_map.areas)
    for area in system_map.areas:
        if (
            area.line_count * _MAJOR_SHARE > mapped
            and area.name not in referenced
            and area.name not in system_map.foundations
        ):
            yield _warning(
                "unmapped-area",
                f"major area {area.name!r} ({area.line_count} of {mapped} mapped "
                "lines) is the area of no architecture node",
            )


def _is_gate(badge: str) -> bool:
    return badge.strip().upper() in _GATE_BADGES


_GOOD_WORDS = frozenset(
    "accepted approved clean complete merged next ok pass passed passes ready success valid".split()
)
_BAD_WORDS = frozenset(
    "blocked conflict conflicts crash denied error errors exhausted fail failed fails failure "
    "invalid not refused rejected timeout".split()
)


def _joins_outcomes(label: str) -> bool:
    """Whether a label such as "PASS or REJECTED" stands for a success and a failure at once."""
    parts = [
        set(re.findall("[a-z]+", part))
        for part in re.split(r"\b(?:or|and)\b|[/,;|&+]", label.lower())
    ]
    bad = [not _BAD_WORDS.isdisjoint(words) for words in parts]
    good = [not _GOOD_WORDS.isdisjoint(words) for words in parts]
    return any(bad) and any(g and not b for g, b in zip(good, bad, strict=True))


def _outcome_issues(
    what: str, edges: Iterable[ArchEdge | FlowEdge]
) -> Iterator[ArchValidationIssue]:
    for edge in edges:
        if _joins_outcomes(edge.label):
            yield _warning(
                "mixed-outcome",
                f"{what} {_edge_name(edge)} stands for a success and a failure: {edge.label!r}; "
                "give each its own edge, which may join the same two nodes, with its own label "
                "and path or kind",
            )


def _is_verdict(label: str) -> bool:
    return not _VERDICT_WORDS.isdisjoint(re.findall("[a-z]+", label.lower()))


def _gate_flow_issues(
    architecture: ArchitectureDiagram, flow: FlowchartDiagram | None
) -> Iterator[ArchValidationIssue]:
    gates = [node.id for node in architecture.nodes if _is_gate(node.badge)]
    # "branch" is the kind of every edge without one, so only the shape of the flow tells.
    edges = [edge for _, chart in _charts(flow) for edge in chart.edges]
    branches = (
        len({edge.source for edge in edges}) < len(edges)
        or any(edge.kind == "stop" for edge in edges)
        or any(node.kind == "stop" for _, chart in _charts(flow) for node in chart.nodes)
    )
    if gates and not branches:
        yield _warning(
            "gate-without-branch",
            f"the architecture has a gate or review ({_names(gates)}), but {_FLOW} "
            "has no branch or stop",
        )


# -- paths -----------------------------------------------------------------

_KINDS_WITHOUT_PATH = {"stop", "danger"}  # they have a color of their own


def _path_issues(
    architecture: ArchitectureDiagram | None,
    flow: FlowchartDiagram | None,
    paths: Sequence[FlowPath],
) -> Iterator[ArchValidationIssue]:
    known = [path.id for path in paths]
    if architecture is not None:
        yield from _edge_path_issues("edge", architecture.edges, known)
    for name, chart in _charts(flow):
        yield from _in_chart(name, _edge_path_issues("flow edge", chart.edges, known))
    for detail in flow.details if flow else ():
        if detail.path and detail.path not in known:
            yield _unknown_path(f"detail chart {detail.id!r}", detail.path, known)


def _edge_path_issues(
    what: str, edges: _Edges, known: Sequence[str]
) -> Iterator[ArchValidationIssue]:
    for edge in edges:
        if edge.path and edge.path not in known:
            yield _unknown_path(f"{what} {_edge_name(edge)}", edge.path, known)
        elif known and not edge.path and edge.kind not in _KINDS_WITHOUT_PATH:
            yield _error(
                "edge-without-path",
                f"{what} {_edge_name(edge)} has no path; give it the 'path' that it belongs to, "
                f"one of: {', '.join(known)}",
            )


def _unknown_path(what: str, path: str, known: Sequence[str]) -> ArchValidationIssue:
    valid = f"valid: {', '.join(known)}" if known else "the blueprint has no list 'paths'"
    return _error("unknown-path", f"path of {what} is unknown: {path!r}; {valid}")


def _unused_path_issues(
    architecture: ArchitectureDiagram | None,
    flow: FlowchartDiagram | None,
    paths: Sequence[FlowPath],
) -> Iterator[ArchValidationIssue]:
    used = {edge.path for edge in architecture.edges} if architecture else set()
    used.update(edge.path for _, chart in _charts(flow) for edge in chart.edges)
    for path in paths:
        if path.id not in used:
            yield _warning(
                "unused-path",
                f"no edge has the path {path.id!r}; give it to the edges that belong to it, or "
                "remove it from 'paths'",
            )


# -- flow ------------------------------------------------------------------

_MAX_CHART_NODES = 16


def _charts(flow: FlowchartDiagram | None) -> list[tuple[str, FlowchartDiagram]]:
    """The main chart, which has the name "", and the detail charts by their ids."""
    if flow is None:
        return []
    return [("", flow), *((detail.id, detail.diagram) for detail in flow.details)]


def _in_chart(name: str, issues: Iterable[ArchValidationIssue]) -> Iterator[ArchValidationIssue]:
    """``issues`` with the name of the chart in their messages, if it is a detail chart."""
    for issue in issues:
        yield (
            replace(issue, message=f"in the detail chart {name!r}: {issue.message}")
            if name
            else issue
        )


def _flow_issues(flow: FlowchartDiagram, system_map: SystemMap) -> Iterator[ArchValidationIssue]:
    for name, chart in _charts(flow):
        yield from _in_chart(name, _chart_issues(chart, system_map, is_main=not name))


def _detail_issues(flow: FlowchartDiagram) -> Iterator[ArchValidationIssue]:
    """Issues of the detail charts, and of the steps that open them."""
    details = [detail.id for detail in flow.details]
    # From one chart to another; the main one cannot be opened, whatever its name.
    links = [
        FlowEdge(name, node.opens)
        for name, chart in _charts(flow)
        for node in chart.nodes
        if node.opens in details
    ]
    for name, chart in _charts(flow):
        for node in chart.nodes:
            if not node.opens:
                continue
            step = f"flow step {node.id!r}"
            if node.opens not in details:
                issue = _error(
                    "unknown-detail",
                    f"{step} opens an unknown detail chart: {node.opens!r}; "
                    f"valid: {', '.join(details) or 'none'}",
                )
            elif node.opens == name:
                issue = _error("unknown-detail", f"{step} opens the chart that it is in")
            elif name in _reachable(node.opens, links):
                issue = _error(
                    "unknown-detail",
                    f"{step} opens the detail chart {node.opens!r}, which leads back to the chart "
                    "that the step is in",
                )
            else:
                continue
            yield from _in_chart(name, [issue])
    # A step that no arrow leads a reader to opens nothing for them.
    opened = _reachable(
        "",
        [
            FlowEdge(name, node.opens)
            for name, chart in _charts(flow)
            for node in _read_nodes(chart)
            if node.opens in details
        ],
    )
    for detail in flow.details:
        if detail.id not in opened:
            yield _error(
                "unopened-detail",
                f"no step that a reader reaches from the main chart opens the detail chart "
                f"{detail.id!r}; name it in 'opens' of the step that it explains",
            )
        kinds = {node.kind for node in detail.diagram.nodes}
        missing = [] if "start" in kinds else ["'start'"]
        if not kinds & {"end", "stop"}:
            missing.append("'end' or 'stop'")
        if missing:
            yield _error(
                "detail-ends",
                f"detail chart {detail.id!r} has no node of the kind "
                f"{' and none of the kind '.join(missing)}",
            )


def _read_nodes(diagram: FlowchartDiagram) -> list[FlowNode]:
    """The nodes that a reader reaches from a start by following the arrows.

    These are all nodes if there is no start, which is an error of its own.
    """
    starts = {node.id for node in diagram.nodes if node.kind == "start"}
    if not starts:
        return list(diagram.nodes)
    read = starts.union(*(_reachable(start, diagram.edges) for start in starts))
    return [node for node in diagram.nodes if node.id in read]


def _chart_issues(
    diagram: FlowchartDiagram, system_map: SystemMap, *, is_main: bool
) -> Iterator[ArchValidationIssue]:
    yield from _area_issues(
        "flow node", ((node.id, node.area) for node in diagram.nodes), system_map
    )
    kinds = {node.kind for node in diagram.nodes}
    for kind in ("start", "end") if is_main else ():  # see detail-ends for the others
        if kind not in kinds:
            yield _error(f"flow-without-{kind}", f"{_FLOW} has no node of the kind {kind!r}")
    starts = [node.id for node in diagram.nodes if node.kind == "start"]
    yield from _orphan_issues(
        "flow node", [node.id for node in diagram.nodes], diagram.edges, starts
    )
    for node in diagram.nodes:
        if node.kind != "decision":
            continue
        leaving = [edge for edge in diagram.edges if edge.source == node.id]
        if len(leaving) < 2:
            yield _error(
                "incomplete-decision",
                f"decision {node.id!r} needs at least 2 outgoing edges, not {len(leaving)}",
            )
        for edge in leaving:
            if not edge.label:
                yield _error(
                    "unlabeled-decision",
                    f"edge {_edge_name(edge)} leaves a decision, so it needs a label",
                )
        limit = LABEL_LIMITS["flow_node_subtitle"]
        if len(node.subtitle) > limit:
            yield _warning(
                "long-subtitle",
                f"subtitle of decision {node.id!r} has {len(node.subtitle)} "
                f"characters, more than {limit}: {node.subtitle!r}",
            )
    yield from _label_issues(
        "flow node", ((repr(node.id), node) for node in diagram.nodes), {"label": "flow_node_label"}
    )
    yield from _label_issues("flow edge", _named(diagram.edges), {"label": "flow_edge_label"})
    yield from _outcome_issues("flow edge", diagram.edges)
    if len(diagram.nodes) > _MAX_CHART_NODES:
        yield _warning(
            "crowded-flow",
            f"the flow chart has {len(diagram.nodes)} nodes (recommended <= {_MAX_CHART_NODES}); "
            "move a busy path into a detail chart in 'details' that a node opens with 'opens', "
            "but never drop a failure, an approval, a bypass or a write for it",
        )


# -- optional diagrams -----------------------------------------------------

_MAX_ACTORS = 5
_MAX_MESSAGES = 12
_MAX_HEADLINES = 2
_MAX_SHOWN_FRAGMENTS = 2
_MAX_TABLES = 5
_MAX_COLUMNS = 8
_MAX_FOREIGN_KEYS = 6
_MAX_STATE_TRANSITIONS = 2  # for each state
_MAX_STAGES = 6
_MAX_LAYERS = 7


def _diagram_issues(spec: dict, system_map: SystemMap) -> Iterator[ArchValidationIssue]:
    """Issues of the optional diagrams, each checked on its own."""
    if "swimlane" in spec:
        try:
            swimlane = swimlane_from_blueprint(spec["swimlane"])
        except ValueError as error:
            yield _error("schema", str(error))
        else:
            yield from _area_issues(
                "swimlane step", ((step.id, step.area) for step in swimlane.steps), system_map
            )
    if "sequence" in spec:
        try:
            sequence = sequence_from_blueprint(spec["sequence"])
        except ValueError as error:
            yield _error("schema", str(error))
        else:
            yield from _area_issues(
                "sequence actor", ((actor.id, actor.area) for actor in sequence.actors), system_map
            )
            yield from _sequence_budget_issues(sequence)
    if "data_model" in spec:
        try:
            model = data_model_from_blueprint(spec["data_model"])
        except ValueError as error:
            yield _error("schema", str(error))
        else:
            yield from _area_issues(
                "entity", ((entity.id, entity.area) for entity in model.entities), system_map
            )
    if "db_schema" in spec:
        try:
            database = db_schema_from_blueprint(spec["db_schema"])
        except ValueError as error:
            yield _error("schema", str(error))
        else:
            yield from _db_budget_issues(database)
    if "state_machine" in spec:
        try:
            machine = state_machine_from_blueprint(spec["state_machine"])
        except ValueError as error:
            yield _error("schema", str(error))
        else:
            yield from _area_issues(
                "state", ((state.id, state.area) for state in machine.states), system_map
            )
            yield from _state_budget_issues(machine)
    if "service_blueprint" in spec:
        try:
            service = service_blueprint_from_blueprint(spec["service_blueprint"])
        except ValueError as error:
            yield _error("schema", str(error))
        else:
            yield from _over_budget(
                "too-many-stages",
                "stages of the service blueprint",
                len(service.stages),
                _MAX_STAGES,
            )
    if "layers" in spec:
        try:
            stack = layers_from_blueprint(spec["layers"])
        except ValueError as error:
            yield _error("schema", str(error))
        else:
            yield from _area_issues(
                "layer", ((layer.id, layer.area) for layer in stack.layers), system_map
            )
            yield from _over_budget(
                "too-many-layers", "layers of the stack", len(stack.layers), _MAX_LAYERS
            )


def _over_budget(rule: str, what: str, count: int, most: int) -> Iterator[ArchValidationIssue]:
    if count > most:
        yield _warning(rule, f"{what}: {count} (recommended <= {most}); split or simplify it")


def _sequence_budget_issues(diagram: SequenceDiagram) -> Iterator[ArchValidationIssue]:
    messages = [
        *diagram.messages,
        *(m for f in diagram.fragments for region in f.regions for m in region.messages),
    ]
    headlines = sum(message.kind == "headline" for message in messages)
    yield from _over_budget(
        "too-many-actors", "actors of the sequence", len(diagram.actors), _MAX_ACTORS
    )
    yield from _over_budget(
        "too-many-messages", "messages of the sequence", len(messages), _MAX_MESSAGES
    )
    yield from _over_budget(
        "too-many-headlines", "headline messages of the sequence", headlines, _MAX_HEADLINES
    )
    yield from _over_budget(
        "too-many-fragments",
        "fragments of the sequence",
        len(diagram.fragments),
        _MAX_SHOWN_FRAGMENTS,
    )


def _db_budget_issues(diagram: DbSchemaDiagram) -> Iterator[ArchValidationIssue]:
    yield from _over_budget(
        "too-many-tables", "tables of the database schema", len(diagram.tables), _MAX_TABLES
    )
    for table in diagram.tables:
        # Hidden columns are not drawn, so they do not count.
        yield from _over_budget(
            "too-many-columns", f"columns of table {table.id!r}", len(table.columns), _MAX_COLUMNS
        )
    yield from _over_budget(
        "too-many-foreign-keys",
        "foreign keys of the database schema",
        len(diagram.foreign_keys),
        _MAX_FOREIGN_KEYS,
    )


def _state_budget_issues(diagram: StateMachineDiagram) -> Iterator[ArchValidationIssue]:
    yield from _over_budget(
        "too-many-transitions",
        "transitions of the state machine",
        len(diagram.transitions),
        _MAX_STATE_TRANSITIONS * len(diagram.states),
    )
    for transition in diagram.transitions:
        if not (transition.event or transition.guard or transition.action):
            yield _warning(
                "unlabeled-transition",
                f"transition {transition.source!r} -> {transition.target!r} of the state machine "
                "has no event, guard or action; say what triggers it",
            )


# -- what is left out ------------------------------------------------------


def _location_issues(root: Path, notes: BlueprintNotes) -> Iterator[ArchValidationIssue]:
    places = [
        *((f"item {n} of omitted", item.where) for n, item in enumerate(notes.omitted or (), 1)),
        *((f"item {n} of guarantees", item.where) for n, item in enumerate(notes.guarantees, 1)),
    ]
    for label, where in places:
        if not where:
            continue
        try:
            check_repo_location(root, where)
        except ValueError as error:
            yield _error("unknown-location", f"where of {label} is refused: {where!r}: {error}")


def _omission_node_issues(
    key: str, known: Sequence[str], notes: BlueprintNotes
) -> Iterator[ArchValidationIssue]:
    for number, omission in enumerate(notes.omitted or (), 1):
        name = getattr(omission, key)
        if name and name not in known:
            yield _error(
                "unknown-omission-node",
                f"{key} of item {number} of omitted is unknown: {name!r}; "
                f"valid: {', '.join(known) or 'none'}",
            )


def _explained(notes: BlueprintNotes) -> set[str]:
    """The nodes of the architecture that an omission names."""
    return {omission.node for omission in notes.omitted or ()}


def _oversized_issues(
    diagram: ArchitectureDiagram, notes: BlueprintNotes, system_map: SystemMap
) -> Iterator[ArchValidationIssue]:
    boxes = defaultdict(list)
    for node in diagram.nodes:
        if node.kind != "external":
            boxes[node.area].append(node.id)
    mapped = sum(area.line_count for area in system_map.areas)
    for area in system_map.areas:
        names = boxes[area.name]
        if (
            area.line_count * 100 > mapped * _BOX_SHARE
            and len(names) == 1
            and names[0] not in _explained(notes)
        ):
            yield _warning(
                "oversized-box",
                f"node {names[0]!r} alone stands for the area {area.name!r}, which has "
                f"{area.line_count / mapped:.1%} of the mapped lines (recommended <= "
                f"{_BOX_SHARE}%); split it into two or more boxes, or explain it with an "
                "omission that names it in 'node'",
            )


def _catch_all_issues(
    diagram: ArchitectureDiagram, notes: BlueprintNotes, system_map: SystemMap
) -> Iterator[ArchValidationIssue]:
    if _OTHER not in [area.name for area in system_map.areas]:
        return
    for node in diagram.nodes:
        if node.kind != "external" and node.area == _OTHER and node.id not in _explained(notes):
            yield _warning(
                "catch-all-area",
                f"node {node.id!r} has the area {_OTHER!r}, which only joins what fits nowhere "
                "else; use a more exact area, or explain it with an omission that names it in "
                "'node'",
            )


_HOW_TO_STATE = (
    "say in 'bypass' how it can be skipped, such as the setting and its default, or 'none' if "
    "it cannot be"
)
_DENIAL = re.compile(r"(?:no|none|not|never|nothing)\b", re.IGNORECASE)


def denies_bypass(bypass: str) -> bool:
    """Whether a text that counts as a way around starts by saying that there is none."""
    return can_be_bypassed(bypass) and _DENIAL.match(bypass.strip()) is not None


def _unclear_bypass_issues(
    what: str, nodes: Iterable[ArchNode | FlowNode]
) -> Iterator[ArchValidationIssue]:
    for node in nodes:
        if denies_bypass(node.bypass):
            yield _warning(
                "unclear-bypass",
                f"bypass of {what} {node.id!r} starts by denying one, but marks it as one that "
                "can be bypassed; start with what gets around it, such as a setting, or write "
                "'none: ' and the reason if nothing does",
            )


def _undeclared_gate_issues(diagram: ArchitectureDiagram) -> Iterator[ArchValidationIssue]:
    for node in diagram.nodes:
        if _is_gate(node.badge) and not node.bypass:
            yield _error(
                "undeclared-bypass",
                f"{node.badge.strip().upper()} node {node.id!r} has no bypass; {_HOW_TO_STATE}",
            )


def _undeclared_flow_issues(
    flow: FlowchartDiagram, notes: BlueprintNotes
) -> Iterator[ArchValidationIssue]:
    explained = {o.flow_node for o in notes.omitted or () if o.kind == "failure"}
    # A step is explained as well if the chart that it opens shows more than the happy path.
    telling = {
        detail.id
        for detail in flow.details
        if any(edge.kind in ("stop", "branch", "loop") for edge in detail.diagram.edges)
    }
    explained.update(
        node.id for _, chart in _charts(flow) for node in chart.nodes if node.opens in telling
    )
    for name, chart in _charts(flow):
        yield from _in_chart(name, _undeclared_chart_issues(chart, explained))


def _undeclared_chart_issues(
    diagram: FlowchartDiagram, explained: set[str]
) -> Iterator[ArchValidationIssue]:
    for node in diagram.nodes:
        if node.actor == "person" and node.kind in ("step", "decision") and not node.bypass:
            yield _error(
                "undeclared-bypass",
                f"flow {node.kind} {node.id!r} of a person has no bypass; {_HOW_TO_STATE}",
            )
        if node.kind != "step" or node.can_fail is False or node.id in explained:
            continue
        leaving = [edge.kind for edge in diagram.edges if edge.source == node.id]
        if len(leaving) < 2 or set(leaving) == {"happy"}:
            yield _error(
                "unexplained-failure",
                f"flow step {node.id!r} does not show what happens if it fails; add an edge of "
                "the kind 'branch', 'loop' or 'stop' besides the main one, name it as "
                "'flow_node' in an omission of the kind 'failure', or give it "
                "'can_fail': false if the code shows that it cannot fail",
            )


# -- shared by both diagrams -----------------------------------------------


def _names(names: Iterable[str]) -> str:
    return ", ".join(map(repr, names))


def _edge_name(edge: ArchEdge | FlowEdge) -> str:
    return f"{edge.source!r} -> {edge.target!r}"


def _area_issues(
    what: str, areas: Iterable[tuple[str, str]], system_map: SystemMap
) -> Iterator[ArchValidationIssue]:
    names = [area.name for area in system_map.areas]
    for name, area in areas:
        if area and area not in names:
            yield _error(
                "unknown-area",
                f"area of {what} {name!r} is unknown: {area!r}; "
                f"valid: {', '.join(names) or 'none'}",
            )


def _orphan_issues(
    what: str, names: list[str], edges: _Edges, roots: Sequence[str] = ()
) -> Iterator[ArchValidationIssue]:
    """An error for each node that is not connected to the largest part of the diagram.

    With ``roots``, the part of the first one counts instead. Directions do not matter.
    """
    both = [*edges, *(ArchEdge(edge.target, edge.source) for edge in edges)]
    parts = [{name} | _reachable(name, both) for name in (roots[:1] or names)]
    main = max(parts, key=len)
    for name in names:
        if name not in main:
            yield _error(
                "orphan-node", f"{what} {name!r} is not connected to the rest of the diagram"
            )


def _reachable(start: str, edges: _Edges) -> set[str]:
    """The nodes that the edges lead to from ``start``, which is only one on a cycle."""
    following = defaultdict(list)
    for edge in edges:
        following[edge.source].append(edge.target)
    reached: set[str] = set()
    pending = [start]
    while pending:
        new = set(following[pending.pop()]) - reached
        reached |= new
        pending.extend(new)
    return reached


def _named(edges: _Edges) -> Iterator[tuple[str, ArchEdge | FlowEdge]]:
    return ((_edge_name(edge), edge) for edge in edges)


def _label_issues(
    what: str, items: Iterable[tuple[str, object]], limits: dict[str, str]
) -> Iterator[ArchValidationIssue]:
    """A warning for each text over its limit; ``limits`` has the name of it by field."""
    for name, item in items:
        for field, limit_name in limits.items():
            text, limit = getattr(item, field), LABEL_LIMITS[limit_name]
            if len(text) > limit:
                yield _warning(
                    "long-label",
                    f"{field} of {what} {name} has {len(text)} "
                    f"characters, more than {limit}: {text!r}",
                )
