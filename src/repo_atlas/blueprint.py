"""Blueprints: the diagrams that a repository describes in ``.atlas-arch.json``.

A blueprint has an architecture and a flow. This module says what each may contain, reads
the file and turns it into the diagrams that ``arch_view`` and ``flow_view`` draw. It comes
from the analyzed repository and is therefore untrusted, so every item is checked.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from repo_atlas.common.checks import SENTENCE_CHARS, as_list, as_object, as_text, optional_text
from repo_atlas.common.files import is_reparse_point, read_repo_json

ARCH_FILENAME = ".atlas-arch.json"

_MAX_NODES = 40
_MAX_EDGES = 80
_MAX_COLUMN = 7  # the highest that a blueprint may ask for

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
                        },
                        ["id", "label"],
                        _MAX_NODES,
                        1,
                    ),
                    "edges": edges(FLOW_EDGE_KINDS, "branch", "flow_edge_label"),
                },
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


def _kind(item: dict, where: str, default: str, allowed: tuple[str, ...]) -> str:
    kind = item.get("kind", default)
    if kind not in allowed:
        raise ValueError(f"kind of {where} is unknown: {kind!r}; valid: {', '.join(allowed)}")
    return kind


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
        nodes[node_id] = FlowNode(
            node_id,
            as_text(item.get("label"), f"label of {label}", SENTENCE_CHARS),
            _optional(item, "subtitle", label),
            _kind(item, label, "step", FLOW_NODE_KINDS),
            _optional(item, "area", label),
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
                _kind(item, label, "branch", FLOW_EDGE_KINDS),
            )
        )
    return FlowchartDiagram(
        tuple(nodes.values()), tuple(edges), "blueprint", _optional(flow, "note", where)
    )
