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
    LABEL_LIMITS,
    ArchEdge,
    ArchitectureDiagram,
    ArchNode,
    BlueprintNotes,
    FlowchartDiagram,
    FlowEdge,
    architecture_from_blueprint,
    flow_from_blueprint,
    notes_from_blueprint,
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
                checked = renamed_links(checked, original_names(session)) or checked
            checked = renamed_links(checked, dict(session.overrides.rename_areas)) or checked
    except ValueError as error:
        yield _error("invalid-blueprint", str(error))
        return
    if not any(checked.get(key) for key in ("nodes", "edges", "zones", "flow")):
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

    try:
        notes = notes_from_blueprint(checked)
    except ValueError as error:
        yield _error("schema", str(error))
        return
    yield from _location_issues(root, notes)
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
        yield from _omission_node_issues("node", architecture, notes)
    if flow is not None or not checked.get("flow"):
        yield from _omission_node_issues("flow_node", flow, notes)
    if architecture is not None:
        yield from _undeclared_gate_issues(architecture)
        # Only an area that nobody named is a catch-all: neither a file nor the session did.
        if load_map_files(root)[0] is None and original_names(session).get(_OTHER) is None:
            yield from _catch_all_issues(architecture, notes, system_map)
    if flow is not None:
        yield from _undeclared_flow_issues(flow, notes)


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
                "with a verdict (a label such as PASS or REJECTED) or back to an "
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


def _is_verdict(label: str) -> bool:
    return not _VERDICT_WORDS.isdisjoint(re.findall("[a-z]+", label.lower()))


def _gate_flow_issues(
    architecture: ArchitectureDiagram, flow: FlowchartDiagram | None
) -> Iterator[ArchValidationIssue]:
    gates = [node.id for node in architecture.nodes if _is_gate(node.badge)]
    # "branch" is the kind of every edge without one, so only the shape of the flow tells.
    sources = [edge.source for edge in flow.edges] if flow else []
    branches = (
        len(set(sources)) < len(sources)
        or flow is not None
        and (
            any(node.kind == "stop" for node in flow.nodes)
            or any(edge.kind == "stop" for edge in flow.edges)
        )
    )
    if gates and not branches:
        yield _warning(
            "gate-without-branch",
            f"the architecture has a gate or review ({_names(gates)}), but {_FLOW} "
            "has no branch or stop",
        )


# -- flow ------------------------------------------------------------------


def _flow_issues(diagram: FlowchartDiagram, system_map: SystemMap) -> Iterator[ArchValidationIssue]:
    yield from _area_issues(
        "flow node", ((node.id, node.area) for node in diagram.nodes), system_map
    )
    kinds = {node.kind for node in diagram.nodes}
    for kind in ("start", "end"):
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
    key: str, diagram: ArchitectureDiagram | FlowchartDiagram | None, notes: BlueprintNotes
) -> Iterator[ArchValidationIssue]:
    known = [node.id for node in diagram.nodes] if diagram else []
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


def _undeclared_gate_issues(diagram: ArchitectureDiagram) -> Iterator[ArchValidationIssue]:
    for node in diagram.nodes:
        if _is_gate(node.badge) and not node.bypass:
            yield _error(
                "undeclared-bypass",
                f"{node.badge.strip().upper()} node {node.id!r} has no bypass; {_HOW_TO_STATE}",
            )


def _undeclared_flow_issues(
    diagram: FlowchartDiagram, notes: BlueprintNotes
) -> Iterator[ArchValidationIssue]:
    explained = {o.flow_node for o in notes.omitted or () if o.kind == "failure"}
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
