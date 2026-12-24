"""Blueprints: the diagrams that a repository describes in ``.atlas-arch.json``.

A blueprint has an architecture and a flow, and notes on what these leave out. This module
says what each may contain, reads the file and turns it into the diagrams that ``arch_view``
and ``flow_view`` draw. It comes from the analyzed repository and is therefore untrusted, so
every item is checked.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from atlas.common.checks import SENTENCE_CHARS, as_list, as_object, as_text, optional_text
from atlas.common.files import is_reparse_point, read_repo_json

ARCH_FILENAME = ".atlas-arch.json"

_MAX_NODES = 40
_MAX_EDGES = 80
_MAX_COLUMN = 7  # the highest that a blueprint may ask for
_MAX_OMISSIONS = 40
_MAX_GUARANTEES = 12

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

# In the order of the legend. Each has a style in arch_view or flow_view.
ARCH_NODE_KINDS = ("focal", "service", "entry", "store", "external")
ARCH_EDGE_KINDS = ("primary", "secondary", "async", "change", "danger")
FLOW_NODE_KINDS = ("start", "step", "decision", "end", "stop")
FLOW_EDGE_KINDS = ("happy", "branch", "loop", "stop")
FLOW_ACTORS = ("system", "person")
OMISSION_KINDS = ("bypass", "failure", "step", "component", "rule")
AUTHORS = ("agent", "person")


@dataclass(frozen=True)
class ArchNode:
    id: str
    title: str
    subtitle: str = ""
    badge: str = "SVC"
    kind: str = "service"  # see ARCH_NODE_KINDS; any other kind is drawn as a service
    zone: str = ""  # id of an ArchZone
    step: str = ""
    area: str = ""  # the area of the map that a click opens
    column: int | None = None  # None to follow from the edges
    bypass: str = ""  # how this approval can be skipped, or "none"; "" if not stated


@dataclass(frozen=True)
class ArchEdge:
    source: str
    target: str
    label: str = ""
    kind: str = "primary"  # see ARCH_EDGE_KINDS; any other kind is drawn as primary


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


@dataclass(frozen=True)
class FlowNode:
    id: str
    label: str
    subtitle: str = ""
    kind: str = "step"  # one of FLOW_NODE_KINDS
    area: str = ""  # the area of the map that a click opens
    bypass: str = ""  # how this check can be skipped, or "none"; "" if not stated
    actor: str = "system"  # one of FLOW_ACTORS
    can_fail: bool | None = None  # None if not stated


@dataclass(frozen=True)
class FlowEdge:
    source: str
    target: str
    label: str = ""
    kind: str = "branch"  # one of FLOW_EDGE_KINDS


@dataclass(frozen=True)
class FlowchartDiagram:
    nodes: tuple[FlowNode, ...]
    edges: tuple[FlowEdge, ...]
    source: str = "automatic"  # automatic | story | blueprint
    note: str = ""


@dataclass(frozen=True)
class Omission:
    """Something that the diagrams leave out on purpose."""

    what: str
    reason: str
    kind: str = "component"  # one of OMISSION_KINDS
    node: str = ""  # id of an ArchNode
    flow_node: str = ""  # id of a FlowNode
    where: str = ""  # a file of the repository, optionally with ":" and a line number


@dataclass(frozen=True)
class Guarantee:
    """A rule that always holds, or holds unless ``bypass`` turns it off."""

    text: str
    bypass: str = ""
    where: str = ""  # as in Omission


@dataclass(frozen=True)
class BlueprintNotes:
    """What a blueprint says besides its diagrams."""

    omitted: tuple[Omission, ...] | None  # None if not stated; empty if nothing is left out
    guarantees: tuple[Guarantee, ...]
    written_by: str  # one of AUTHORS, or "" if not stated


# -- File and schema -------------------------------------------------------


def load_arch_spec(repo_root: Path) -> dict | None:
    """The blueprint file of a repository, or None if it has none.

    Raises ``ValueError`` for a file that is a link or another reparse point, too large,
    not valid JSON, or that does not describe a valid diagram.
    """
    root = Path(repo_root)
    if is_reparse_point(root, ARCH_FILENAME):
        raise ValueError(f"cannot read {ARCH_FILENAME}: it is a link or another reparse point")
    spec = read_repo_json(root, ARCH_FILENAME)
    if spec is None:
        return None
    # Building checks every item. Edges or zones without any nodes are a mistake as well.
    if any(key in spec for key in ("nodes", "edges", "zones")):
        architecture_from_blueprint(spec)
    if "flow" in spec:
        flow = as_object(spec["flow"], f"flow in {ARCH_FILENAME}")
        if flow:
            flow_from_blueprint(flow)
    notes_from_blueprint(spec)
    return spec


def arch_schema() -> dict:
    """A fresh JSON Schema of ``.atlas-arch.json``, for whoever writes a blueprint.

    It lists the kinds that have a style of their own. ``recommended_label_limits`` is an
    annotation: see ``LABEL_LIMITS``. That ids are unique and that edges connect two
    different known nodes cannot be said in a schema, so the descriptions tell it.
    """

    def text(description: str = "", *, required: bool = False) -> dict:
        schema: dict = {"type": "string", "maxLength": SENTENCE_CHARS}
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
    where = text(
        "The file that shows it: a path relative to the repository with '/' between its parts, "
        "optionally followed by ':' and a line number, such as src/app/config.py:41."
    )
    bypass = (
        "can be skipped, such as the setting and its default. The word none says that it cannot be."
    )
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
                            "node_badge", "Such as EXT, ENTRY, CORE, GATE, REVIEW, STORE or SVC."
                        ),
                        "default": "SVC",
                    },
                    "kind": kind(ARCH_NODE_KINDS, "service"),
                    "zone": text("The id of a zone."),
                    "step": {**label("node_step", "Such as 01."), "type": ["string", "integer"]},
                    "area": text(f"{area} Leave it out for an external node."),
                    "column": {
                        "type": ["integer", "null"],
                        "minimum": 0,
                        "maximum": _MAX_COLUMN,
                        "description": "Leave it out to follow from the edges.",
                    },
                    "bypass": text(
                        f"How this approval or check {bypass} Needed with the badge GATE or REVIEW."
                    ),
                },
                ["id", "title"],
                _MAX_NODES,
                1,
            ),
            "edges": edges(ARCH_EDGE_KINDS, "primary", "edge_label"),
            "flow": {
                "type": "object",
                "properties": {
                    "note": text("Shown below the flowchart."),
                    "nodes": items(
                        {
                            "id": text("Unique among the nodes of the flow.", required=True),
                            "label": label("flow_node_label", required=True),
                            "subtitle": label("flow_node_subtitle"),
                            "kind": kind(FLOW_NODE_KINDS, "step"),
                            "area": text(area),
                            "bypass": text(
                                f"How this approval or check {bypass} Needed for a step or "
                                "decision of a person."
                            ),
                            "actor": {
                                **kind(FLOW_ACTORS, "system"),
                                "description": "person for a step that a person has to do.",
                            },
                            "can_fail": {
                                "type": "boolean",
                                "description": "Whether this step can fail; leave it out if "
                                "unknown. A step needs an edge of the kind branch, loop or stop "
                                "besides another edge, or false here if the code shows that it "
                                "cannot fail, or an omission of the kind failure.",
                            },
                        },
                        ["id", "label"],
                        _MAX_NODES,
                        1,
                    ),
                    "edges": edges(FLOW_EDGE_KINDS, "branch", "flow_edge_label"),
                },
            },
            "omitted": {
                **items(
                    {
                        "what": text("What is left out.", required=True),
                        "reason": text("Why it is left out.", required=True),
                        "kind": kind(OMISSION_KINDS, "component"),
                        "node": text("The id of the node of the architecture that it concerns."),
                        "flow_node": text("The id of the node of the flow that it concerns."),
                        "where": where,
                    },
                    ["what", "reason"],
                    _MAX_OMISSIONS,
                ),
                "description": "What the diagrams leave out: each failure, bypass, step, "
                "component or rule that a reader would miss. Always give this list; an empty one "
                "states that nothing is left out.",
            },
            "guarantees": {
                **items(
                    {
                        "text": text(
                            "A rule that always holds, or holds by default.", required=True
                        ),
                        "bypass": text(
                            "What turns it off, such as a setting. Leave it out if nothing does."
                        ),
                        "where": where,
                    },
                    ["text"],
                    _MAX_GUARANTEES,
                ),
                "description": "The rules that the code enforces.",
            },
            "written_by": {
                "type": "string",
                "enum": list(AUTHORS),
                "description": "Who wrote this blueprint. Leave it out if unknown.",
            },
        },
        # Edges and zones mean nothing without nodes.
        "dependentRequired": {"edges": ["nodes"], "zones": ["nodes"]},
        "recommended_label_limits": dict(LABEL_LIMITS),
    }


# -- Reading ---------------------------------------------------------------


def _items(
    data: dict, key: str, where: str, allowed: Sequence[str], at_most: int
) -> list[tuple[dict, str]]:
    """The objects in the list at ``key``, each with a description for messages."""
    items = as_list(data.get(key, []), f"{key} in {where}")
    if len(items) > at_most:
        raise ValueError(f"{where} has more than {at_most} {key}")
    labels = [f"item {number} of {key} in {where}" for number in range(1, len(items) + 1)]
    return [
        (as_object(item, label, allowed), label) for item, label in zip(items, labels, strict=False)
    ]


def _optional(item: dict, key: str, where: str, default: str = "") -> str:
    return optional_text(item, key, where, SENTENCE_CHARS) if key in item else default


def _new_id(item: dict, where: str, known: Iterable[str]) -> str:
    value = as_text(item.get("id"), f"id of {where}", SENTENCE_CHARS)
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


def _choice(item: dict, key: str, where: str, default: str, allowed: tuple[str, ...]) -> str:
    if key not in item:
        return default
    value = item[key]
    if value not in allowed:
        raise ValueError(f"{key} of {where} is unknown: {value!r}; valid: {', '.join(allowed)}")
    return value


def architecture_from_blueprint(spec: dict) -> ArchitectureDiagram:
    where = ARCH_FILENAME
    zones: dict[str, ArchZone] = {}
    for item, label in _items(spec, "zones", where, ("id", "label"), _MAX_NODES):
        zone_id = _new_id(item, label, zones)
        zones[zone_id] = ArchZone(
            zone_id, as_text(item.get("label"), f"label of {label}", SENTENCE_CHARS)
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
                f"column of {label} must be a whole number from 0 to {_MAX_COLUMN}: {column!r}"
            )
        nodes[node_id] = ArchNode(
            id=node_id,
            title=as_text(item.get("title"), f"title of {label}", SENTENCE_CHARS),
            subtitle=_optional(item, "subtitle", label),
            badge=_optional(item, "badge", label, "SVC"),
            kind=_optional(item, "kind", label, "service"),
            zone=zone,
            step=str(step) if type(step) is int else _optional(item, "step", label),
            area=_optional(item, "area", label),
            column=column,
            bypass=_optional(item, "bypass", label),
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


def flow_from_blueprint(flow: dict) -> FlowchartDiagram:
    where = f"flow in {ARCH_FILENAME}"
    nodes: dict[str, FlowNode] = {}
    for item, label in _items(
        flow, "nodes", where, tuple(FlowNode.__dataclass_fields__), _MAX_NODES
    ):
        node_id = _new_id(item, label, nodes)
        can_fail = item.get("can_fail")
        if "can_fail" in item and not isinstance(can_fail, bool):
            raise ValueError(f"can_fail of {label} must be true or false: {can_fail!r}")
        nodes[node_id] = FlowNode(
            node_id,
            as_text(item.get("label"), f"label of {label}", SENTENCE_CHARS),
            _optional(item, "subtitle", label),
            _choice(item, "kind", label, "step", FLOW_NODE_KINDS),
            _optional(item, "area", label),
            _optional(item, "bypass", label),
            _choice(item, "actor", label, "system", FLOW_ACTORS),
            can_fail,
        )
    if not nodes:
        raise ValueError(f"nodes of {where} must not be empty")
    edges = []
    for item, label in _items(
        flow, "edges", where, tuple(FlowEdge.__dataclass_fields__), _MAX_EDGES
    ):
        source, target = _ends(item, label, nodes)
        edges.append(
            FlowEdge(
                source,
                target,
                _optional(item, "label", label),
                _choice(item, "kind", label, "branch", FLOW_EDGE_KINDS),
            )
        )
    return FlowchartDiagram(
        tuple(nodes.values()), tuple(edges), "blueprint", _optional(flow, "note", where)
    )


def notes_from_blueprint(spec: dict) -> BlueprintNotes:
    """What a blueprint leaves out and guarantees, and who wrote it.

    Whether the nodes and files that it names exist is for ``validate_arch_spec`` to say.
    """
    where = ARCH_FILENAME
    omitted = [
        Omission(
            what=as_text(item.get("what"), f"what of {label}", SENTENCE_CHARS),
            reason=as_text(item.get("reason"), f"reason of {label}", SENTENCE_CHARS),
            kind=_choice(item, "kind", label, "component", OMISSION_KINDS),
            node=_optional(item, "node", label),
            flow_node=_optional(item, "flow_node", label),
            where=_optional(item, "where", label),
        )
        for item, label in _items(
            spec, "omitted", where, tuple(Omission.__dataclass_fields__), _MAX_OMISSIONS
        )
    ]
    guarantees = [
        Guarantee(
            text=as_text(item.get("text"), f"text of {label}", SENTENCE_CHARS),
            bypass=_optional(item, "bypass", label),
            where=_optional(item, "where", label),
        )
        for item, label in _items(
            spec, "guarantees", where, tuple(Guarantee.__dataclass_fields__), _MAX_GUARANTEES
        )
    ]
    return BlueprintNotes(
        omitted=tuple(omitted) if "omitted" in spec else None,
        guarantees=tuple(guarantees),
        written_by=_choice(spec, "written_by", where, "", AUTHORS),
    )
