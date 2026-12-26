"""Blueprints: the diagrams that a repository describes in ``.atlas-arch.json``.

A blueprint has an architecture and a flow, whose busy steps may have charts of their own,
the paths that lead through both, and notes on what these leave out. It may also have a
swimlane, a sequence, a data model, a database schema, a state machine, a service blueprint
and a stack of layers, each optional. This module says what each may contain, reads the file
and turns it into the diagrams that ``arch_view`` and ``flow_view`` draw. It comes from the
analyzed repository and is therefore untrusted, so every item is checked.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from atlas.common.checks import SENTENCE_CHARS, as_list, as_object, as_text, optional_text
from atlas.common.files import is_reparse_point, read_repo_json

ARCH_FILENAME = ".atlas-arch.json"

_MAX_NODES = 40
_MAX_EDGES = 80
_MAX_COLUMN = 7  # the highest that a blueprint may ask for
_MAX_OMISSIONS = 40
_MAX_GUARANTEES = 12
_MAX_IMPORTANT = 6  # omissions, as many as a figure has room for
_MAX_PATHS = 4
_MAX_DETAILS = 4
# Unlike the lengths below, these are refused.
_MAX_PATH_NAME = 28
_MAX_DETAIL_TITLE = 40
# Of the optional diagrams, which also use _MAX_NODES and _MAX_EDGES.
_MAX_FRAGMENTS = 10
_MAX_FIELDS = 80  # of an entity, or columns of a table
_MAX_INDEXES = 20
_MAX_HIDDEN_COLUMNS = 10_000
_MAX_CARDINALITY = 12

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
SWIMLANE_ORIENTATIONS = ("horizontal", "vertical")
SWIMLANE_EDGE_KINDS = ("normal", "handoff", "focal", "danger")
SEQUENCE_MESSAGE_KINDS = ("sync", "return", "async", "headline")
SEQUENCE_FRAGMENT_OPERATORS = ("alt", "opt", "loop")
ER_FIELD_ROLES = ("attribute", "pk", "fk")
DB_CONSTRAINTS = ("PK", "FK", "UQ", "NN")
DB_ON_DELETE = ("", "CASCADE", "RESTRICT", "SET NULL", "NO ACTION")
STATE_KINDS = ("normal", "focal", "initial", "terminal")
STATE_DIRECTIONS = ("lr", "td")
SERVICE_BLUEPRINT_LAYERS = ("evidence", "customer", "frontstage", "backstage", "support")
SERVICE_BLUEPRINT_REQUIRED_LAYERS = ("customer", "frontstage", "backstage")
LAYER_DIRECTIONS = ("", "up", "down")
# The keys of the optional diagrams in a blueprint: those that are drawn, which ``export``
# offers as figures, and those that are only read and checked.
DIAGRAM_KEYS = ("swimlane", "sequence", "data_model", "db_schema")
UNDRAWN_DIAGRAM_KEYS = ("state_machine", "service_blueprint", "layers")

_MAX_CELLS = _MAX_NODES * len(SERVICE_BLUEPRINT_LAYERS)
_MIN_LAYERS = 2


@dataclass(frozen=True)
class FlowPath:
    """A way through the system that a reader can follow in all diagrams."""

    id: str
    name: str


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
    bypass: str = ""  # see can_be_bypassed; "" if not stated


@dataclass(frozen=True)
class ArchEdge:
    source: str
    target: str
    label: str = ""
    kind: str = "primary"  # see ARCH_EDGE_KINDS; any other kind is drawn as primary
    path: str = ""  # id of a FlowPath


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
    bypass: str = ""  # see can_be_bypassed; "" if not stated
    actor: str = "system"  # one of FLOW_ACTORS
    can_fail: bool | None = None  # None if not stated
    opens: str = ""  # id of the DetailChart that shows what happens in this step


@dataclass(frozen=True)
class FlowEdge:
    source: str
    target: str
    label: str = ""
    kind: str = "branch"  # one of FLOW_EDGE_KINDS
    path: str = ""  # id of a FlowPath


@dataclass(frozen=True)
class FlowchartDiagram:
    nodes: tuple[FlowNode, ...]
    edges: tuple[FlowEdge, ...]
    source: str = "automatic"  # automatic | story | blueprint
    note: str = ""
    details: tuple[DetailChart, ...] = ()


@dataclass(frozen=True)
class DetailChart:
    """What happens in a step of the flow, as a chart of its own."""

    id: str
    title: str
    diagram: FlowchartDiagram  # without details of its own
    path: str = ""  # id of the FlowPath that the chart is about


@dataclass(frozen=True)
class Omission:
    """Something that the diagrams leave out on purpose."""

    what: str
    reason: str
    kind: str = "component"  # one of OMISSION_KINDS
    node: str = ""  # id of an ArchNode
    flow_node: str = ""  # id of a FlowNode
    where: str = ""  # a file of the repository, optionally with ":" and a line number
    important: bool = False  # shown before the others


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


@dataclass(frozen=True)
class SwimlaneLane:
    id: str
    label: str


@dataclass(frozen=True)
class SwimlaneStep:
    id: str
    lane: str  # id of a SwimlaneLane
    label: str
    subtitle: str = ""
    area: str = ""  # the area of the map that a click opens
    focal: bool = False


@dataclass(frozen=True)
class SwimlaneEdge:
    source: str  # id of a SwimlaneStep
    target: str
    label: str = ""
    kind: str = "normal"  # one of SWIMLANE_EDGE_KINDS


@dataclass(frozen=True)
class SwimlaneDiagram:
    lanes: tuple[SwimlaneLane, ...]
    steps: tuple[SwimlaneStep, ...]
    edges: tuple[SwimlaneEdge, ...]
    orientation: str = "horizontal"  # one of SWIMLANE_ORIENTATIONS
    note: str = ""
    source: str = "blueprint"


@dataclass(frozen=True)
class SequenceActor:
    id: str
    label: str
    subtitle: str = ""
    area: str = ""  # the area of the map that a click opens
    focal: bool = False


@dataclass(frozen=True)
class SequenceMessage:
    source: str  # id of a SequenceActor, which may also be the target
    target: str
    label: str
    kind: str = "sync"  # one of SEQUENCE_MESSAGE_KINDS
    activate: bool = False


@dataclass(frozen=True)
class SequenceFragmentRegion:
    guard: str
    messages: tuple[SequenceMessage, ...]


@dataclass(frozen=True)
class SequenceFragment:
    operator: str  # one of SEQUENCE_FRAGMENT_OPERATORS
    regions: tuple[SequenceFragmentRegion, ...]
    after_message: int = 0  # how many of the diagram's messages come before it


@dataclass(frozen=True)
class SequenceDiagram:
    actors: tuple[SequenceActor, ...]
    messages: tuple[SequenceMessage, ...]
    fragments: tuple[SequenceFragment, ...] = ()
    note: str = ""
    source: str = "blueprint"


@dataclass(frozen=True)
class DataModelField:
    name: str
    role: str = "attribute"  # one of ER_FIELD_ROLES
    type_hint: str = ""


@dataclass(frozen=True)
class DataModelEntity:
    id: str
    name: str
    fields: tuple[DataModelField, ...]
    focal: bool = False
    area: str = ""  # the area of the map that a click opens


@dataclass(frozen=True)
class DataModelRelation:
    source: str  # id of a DataModelEntity, which may also be the target
    target: str
    source_cardinality: str = "1"
    target_cardinality: str = "N"
    label: str = ""


@dataclass(frozen=True)
class DataModelDiagram:
    entities: tuple[DataModelEntity, ...]
    relations: tuple[DataModelRelation, ...]
    note: str = ""
    source: str = "blueprint"


@dataclass(frozen=True)
class DbColumn:
    name: str
    sql_type: str
    constraints: tuple[str, ...] = ()  # of DB_CONSTRAINTS


@dataclass(frozen=True)
class DbTable:
    id: str
    name: str
    columns: tuple[DbColumn, ...]
    schema: str = ""
    indexes: tuple[str, ...] = ()
    hidden_columns: int = 0  # how many the table has besides those listed


@dataclass(frozen=True)
class DbForeignKey:
    source_table: str  # id of a DbTable
    source_column: str  # name of one of its columns
    target_table: str
    target_column: str
    on_delete: str = ""  # one of DB_ON_DELETE


@dataclass(frozen=True)
class DbSchemaDiagram:
    tables: tuple[DbTable, ...]
    foreign_keys: tuple[DbForeignKey, ...]
    note: str = ""
    source: str = "blueprint"


@dataclass(frozen=True)
class StateNode:
    id: str
    label: str
    subtitle: str = ""
    kind: str = "normal"  # one of STATE_KINDS
    area: str = ""  # the area of the map that a click opens


@dataclass(frozen=True)
class StateTransition:
    source: str  # id of a StateNode, which may also be the target
    target: str
    event: str = ""
    guard: str = ""
    action: str = ""
    focal: bool = False


@dataclass(frozen=True)
class StateMachineDiagram:
    states: tuple[StateNode, ...]
    transitions: tuple[StateTransition, ...]
    initial: str = ""  # id of a StateNode, or "" if not stated
    terminals: tuple[str, ...] = ()  # ids of StateNodes
    direction: str = "lr"  # one of STATE_DIRECTIONS
    global_note: str = ""  # on transitions that leave every state
    note: str = ""
    source: str = "blueprint"


@dataclass(frozen=True)
class ServiceBlueprintStage:
    id: str
    label: str


@dataclass(frozen=True)
class ServiceBlueprintCell:
    stage: str  # id of a ServiceBlueprintStage
    layer: str  # one of SERVICE_BLUEPRINT_LAYERS
    name: str
    detail: str = ""
    focal: bool = False


@dataclass(frozen=True)
class ServiceBlueprintDiagram:
    stages: tuple[ServiceBlueprintStage, ...]
    cells: tuple[ServiceBlueprintCell, ...]  # at most one for each stage and layer
    note: str = ""
    source: str = "blueprint"


@dataclass(frozen=True)
class LayerBand:
    id: str
    tag: str
    name: str
    sublabel: str = ""
    focal: bool = False
    area: str = ""  # the area of the map that a click opens


@dataclass(frozen=True)
class LayerStackDiagram:
    layers: tuple[LayerBand, ...]  # from top to bottom
    direction: str = ""  # one of LAYER_DIRECTIONS
    direction_label: str = ""
    note: str = ""
    source: str = "blueprint"


_NO_BYPASS = re.compile(r"none\s*(?:\.|:(.*))?", re.IGNORECASE | re.DOTALL)


def can_be_bypassed(bypass: str) -> bool:
    """Whether the ``bypass`` of a node or a rule says how to skip it.

    The text "none", also as in "none: the reason", says that nothing does.
    """
    return bool(bypass.strip()) and not _NO_BYPASS.fullmatch(bypass.strip())


def bypass_reason(bypass: str) -> str:
    """The reason in "none: the reason", or an empty text."""
    found = _NO_BYPASS.fullmatch(bypass.strip())
    return (found[1] or "").strip() if found else ""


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
    paths_from_blueprint(spec)
    notes_from_blueprint(spec)
    for key, parse in (
        ("swimlane", swimlane_from_blueprint),
        ("sequence", sequence_from_blueprint),
        ("data_model", data_model_from_blueprint),
        ("db_schema", db_schema_from_blueprint),
        ("state_machine", state_machine_from_blueprint),
        ("service_blueprint", service_blueprint_from_blueprint),
        ("layers", layers_from_blueprint),
    ):
        if key in spec:
            parse(spec[key])
    return spec


def arch_schema() -> dict:
    """A fresh JSON Schema of ``.atlas-arch.json``, for whoever writes a blueprint.

    It lists the kinds that have a style of their own. ``recommended_label_limits`` is an
    annotation: see ``LABEL_LIMITS``. That ids are unique and that edges connect two
    different known nodes cannot be said in a schema, so the descriptions tell it.
    """

    def text(
        description: str = "", *, required: bool = False, at_most: int = SENTENCE_CHARS
    ) -> dict:
        schema: dict = {"type": "string", "maxLength": at_most}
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
                "label": label(
                    limit,
                    "One outcome: a success and a failure are two edges, which may join "
                    "the same nodes.",
                ),
                "kind": kind(kinds, default),
                "path": text(
                    "The id of a path. Needed if there are paths, except for the kinds stop "
                    "(flow) and danger (architecture), which have a color of their own."
                ),
            },
            ["source", "target"],
            _MAX_EDGES,
        )

    def flow_nodes() -> dict:
        return items(
            {
                "id": text(
                    "Unique among the nodes of the flow and of all its details.", required=True
                ),
                "label": label("flow_node_label", required=True),
                "subtitle": label("flow_node_subtitle"),
                "kind": kind(FLOW_NODE_KINDS, "step"),
                "area": text(area),
                "bypass": text(
                    f"How this approval or check {bypass} Needed for a step or decision of a "
                    "person."
                ),
                "actor": {
                    **kind(FLOW_ACTORS, "system"),
                    "description": "person for a step that a person has to do.",
                },
                "can_fail": {
                    "type": "boolean",
                    "description": "Whether this step can fail; leave it out if unknown. A step "
                    "needs an edge of the kind branch, loop or stop besides another edge, or "
                    "such an edge in the detail chart that it opens, or false here if the code "
                    "shows that it cannot fail, or an omission of the kind failure.",
                },
                "opens": text(
                    "Only for the kind step: the id of the detail chart that shows what happens "
                    "in this step. No chart may open itself, also not through others."
                ),
            },
            ["id", "label"],
            _MAX_NODES,
            1,
        )

    area = "The exact name of an area of the system map, which a click opens."
    where = text(
        "The file that shows it: a path relative to the repository with '/' between its parts, "
        "optionally followed by ':' and a line number, such as src/app/config.py:41."
    )
    bypass = (
        "can be skipped, starting with what does it, such as the setting and its default. If "
        "nothing does: the word none, or none: and the reason, such as none: this is no approval."
    )

    def required_text(description: str = "") -> dict:
        return text(description, required=True)

    def flag(description: str = "") -> dict:
        schema = {"type": "boolean", "default": False}
        return {**schema, "description": description} if description else schema

    def section(description: str, properties: dict, required: list[str]) -> dict:
        return {
            "type": "object",
            "description": description,
            "properties": {**properties, "note": text("Shown below the diagram.")},
            "required": required,
            "additionalProperties": False,
        }

    def messages(at_least: int = 0) -> dict:
        return items(
            {
                "source": required_text("The id of an actor."),
                "target": required_text("The id of an actor, which may be the source."),
                "label": required_text(),
                "kind": kind(SEQUENCE_MESSAGE_KINDS, "sync"),
                "activate": flag(),
            },
            ["source", "target", "label"],
            _MAX_EDGES,
            at_least,
        )

    swimlane = section(
        "Optional: steps in the lanes of those who do them.",
        {
            "orientation": kind(SWIMLANE_ORIENTATIONS, "horizontal"),
            "lanes": items(
                {"id": required_text("Unique among the lanes."), "label": required_text()},
                ["id", "label"],
                _MAX_NODES,
                1,
            ),
            "steps": items(
                {
                    "id": required_text("Unique among the steps."),
                    "lane": required_text("The id of a lane."),
                    "label": required_text(),
                    "subtitle": text(),
                    "area": text(area),
                    "focal": flag(),
                },
                ["id", "lane", "label"],
                _MAX_NODES,
                1,
            ),
            "edges": items(
                {
                    "source": required_text("The id of a step."),
                    "target": required_text("The id of another step."),
                    "label": text(),
                    "kind": kind(SWIMLANE_EDGE_KINDS, "normal"),
                },
                ["source", "target"],
                _MAX_EDGES,
            ),
        },
        ["lanes", "steps"],
    )
    sequence = section(
        "Optional: the messages between actors over time. It needs a message, here or in a "
        "fragment.",
        {
            "actors": items(
                {
                    "id": required_text("Unique among the actors."),
                    "label": required_text(),
                    "subtitle": text(),
                    "area": text(area),
                    "focal": flag(),
                },
                ["id", "label"],
                _MAX_NODES,
                1,
            ),
            "messages": messages(),
            "fragments": items(
                {
                    "operator": {"type": "string", "enum": list(SEQUENCE_FRAGMENT_OPERATORS)},
                    "regions": {
                        **items(
                            {"guard": required_text(), "messages": messages(1)},
                            ["guard", "messages"],
                            2,
                            1,
                        ),
                        "description": "One or two for alt, one for opt and loop.",
                    },
                    "after_message": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": _MAX_EDGES,
                        "default": 0,
                        "description": "How many of the messages come before the fragment.",
                    },
                },
                ["operator", "regions"],
                _MAX_FRAGMENTS,
            ),
        },
        ["actors"],
    )
    data_model = section(
        "Optional: an entity-relationship model of the data.",
        {
            "entities": items(
                {
                    "id": required_text("Unique among the entities."),
                    "name": required_text(),
                    "fields": items(
                        {
                            "name": required_text("Unique among the fields of the entity."),
                            "role": kind(ER_FIELD_ROLES, "attribute"),
                            "type_hint": text(),
                        },
                        ["name"],
                        _MAX_FIELDS,
                    ),
                    "focal": flag(),
                    "area": text(area),
                },
                ["id", "name"],
                _MAX_NODES,
                1,
            ),
            "relations": items(
                {
                    "source": required_text("The id of an entity."),
                    "target": required_text("The id of an entity."),
                    "source_cardinality": {
                        **text(required=True, at_most=_MAX_CARDINALITY),
                        "default": "1",
                    },
                    "target_cardinality": {
                        **text(required=True, at_most=_MAX_CARDINALITY),
                        "default": "N",
                    },
                    "label": text(),
                },
                ["source", "target"],
                _MAX_EDGES,
            ),
        },
        ["entities"],
    )
    db_schema = section(
        "Optional: the physical tables of a database.",
        {
            "tables": items(
                {
                    "id": required_text("Unique among the tables."),
                    "name": required_text(),
                    "columns": items(
                        {
                            "name": required_text("Unique among the columns of the table."),
                            "sql_type": required_text(),
                            "constraints": {
                                "type": "array",
                                "uniqueItems": True,
                                "items": {"type": "string", "enum": list(DB_CONSTRAINTS)},
                            },
                        },
                        ["name", "sql_type"],
                        _MAX_FIELDS,
                        1,
                    ),
                    "schema": text(),
                    "indexes": {
                        "type": "array",
                        "maxItems": _MAX_INDEXES,
                        "items": required_text(),
                    },
                    "hidden_columns": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": _MAX_HIDDEN_COLUMNS,
                        "default": 0,
                        "description": "How many columns the table has besides those listed.",
                    },
                },
                ["id", "name", "columns"],
                _MAX_NODES,
                1,
            ),
            "foreign_keys": items(
                {
                    "source_table": required_text("The id of a table."),
                    "source_column": required_text("The name of one of its columns."),
                    "target_table": required_text("The id of a table."),
                    "target_column": required_text("The name of one of its columns."),
                    "on_delete": {"type": "string", "enum": list(DB_ON_DELETE), "default": ""},
                },
                ["source_table", "source_column", "target_table", "target_column"],
                _MAX_EDGES,
            ),
        },
        ["tables"],
    )
    state_machine = section(
        "Optional: the states of one thing and what moves it from one to another.",
        {
            "states": items(
                {
                    "id": required_text("Unique among the states."),
                    "label": required_text(),
                    "subtitle": text(),
                    "kind": kind(STATE_KINDS, "normal"),
                    "area": text(area),
                },
                ["id", "label"],
                _MAX_NODES,
                1,
            ),
            "transitions": items(
                {
                    "source": required_text("The id of a state."),
                    "target": required_text("The id of a state, which may be the source."),
                    "event": text("What triggers it. Give an event, a guard or an action."),
                    "guard": text("The condition under which it happens."),
                    "action": text("What is done on the way."),
                    "focal": flag(),
                },
                ["source", "target"],
                _MAX_EDGES,
            ),
            "initial": text("The id of the state that it starts in."),
            "terminals": {
                "type": "array",
                "maxItems": _MAX_NODES,
                "uniqueItems": True,
                "items": required_text("The id of a state that it ends in."),
            },
            "direction": kind(STATE_DIRECTIONS, "lr"),
            "global_note": text("Transitions that leave every state, such as a cancellation."),
        },
        ["states"],
    )
    service_blueprint = section(
        "Optional: what a customer does at each stage of a service, and what is behind it.",
        {
            "stages": items(
                {"id": required_text("Unique among the stages."), "label": required_text()},
                ["id", "label"],
                _MAX_NODES,
                1,
            ),
            "cells": {
                **items(
                    {
                        "stage": required_text("The id of a stage."),
                        "layer": {"type": "string", "enum": list(SERVICE_BLUEPRINT_LAYERS)},
                        "name": required_text(),
                        "detail": text(),
                        "focal": flag("At most one cell may be focal."),
                    },
                    ["stage", "layer", "name"],
                    _MAX_CELLS,
                    len(SERVICE_BLUEPRINT_REQUIRED_LAYERS),
                ),
                "description": "At most one for each stage and layer. Each stage needs one in "
                f"each of the layers {', '.join(SERVICE_BLUEPRINT_REQUIRED_LAYERS)}.",
            },
        },
        ["stages", "cells"],
    )
    layers = section(
        "Optional: layers that build on each other, from top to bottom.",
        {
            "layers": items(
                {
                    "id": required_text("Unique among the layers."),
                    "tag": required_text("A short mark, such as L1."),
                    "name": required_text(),
                    "sublabel": text(),
                    "focal": flag("At most one layer may be focal."),
                    "area": text(area),
                },
                ["id", "tag", "name"],
                _MAX_NODES,
                _MIN_LAYERS,
            ),
            "direction": {
                **kind(LAYER_DIRECTIONS, ""),
                "description": "Where an arrow beside the layers points. Empty for no arrow.",
            },
            "direction_label": text("What the arrow means."),
        },
        ["layers"],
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
                    "nodes": flow_nodes(),
                    "edges": edges(FLOW_EDGE_KINDS, "branch", "flow_edge_label"),
                    "details": {
                        **items(
                            {
                                "id": text("Unique among the detail charts.", required=True),
                                "title": text(
                                    "The title of the chart.",
                                    required=True,
                                    at_most=_MAX_DETAIL_TITLE,
                                ),
                                "nodes": flow_nodes(),
                                "edges": edges(FLOW_EDGE_KINDS, "branch", "flow_edge_label"),
                                "note": text("Shown below the chart."),
                                "path": text("The id of the path that the chart is about."),
                            },
                            ["id", "title", "nodes", "edges"],
                            _MAX_DETAILS,
                        ),
                        "description": "Charts for what happens in a busy step, which opens one "
                        "of them with opens. Each has a start, and an end or a stop. Its edges "
                        "connect only its own nodes. Never drop a failure, an approval, a bypass "
                        "or a write to make a chart smaller: move it into one of these.",
                    },
                },
            },
            "paths": {
                **items(
                    {
                        "id": text("Unique among the paths.", required=True),
                        "name": text(
                            "The name in the legend.", required=True, at_most=_MAX_PATH_NAME
                        ),
                    },
                    ["id", "name"],
                    _MAX_PATHS,
                ),
                "description": "The few paths that a reader follows through the architecture and "
                "all flow charts, chosen to suit the system, such as the main path, repair, the "
                "decisions of a person or an automatic way around a person. The first one is the "
                "main path.",
            },
            "omitted": {
                **items(
                    {
                        "what": text("What is left out.", required=True),
                        "reason": text("Why it is left out.", required=True),
                        "kind": kind(OMISSION_KINDS, "component"),
                        "node": text("The id of the node of the architecture that it concerns."),
                        "flow_node": text(
                            "The id of the node of the flow, or of one of its "
                            "details, that it concerns."
                        ),
                        "where": where,
                        "important": {
                            "type": "boolean",
                            "description": f"true for at most {_MAX_IMPORTANT} that no reader "
                            "may miss. They are shown first, as a figure has no room for all.",
                        },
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
            "swimlane": swimlane,
            "sequence": sequence,
            "data_model": data_model,
            "db_schema": db_schema,
            "state_machine": state_machine,
            "service_blueprint": service_blueprint,
            "layers": layers,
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
                _optional(item, "path", label),
            )
        )
    return ArchitectureDiagram(
        tuple(nodes.values()), tuple(edges), tuple(zones.values()), "blueprint"
    )


def paths_from_blueprint(spec: dict) -> tuple[FlowPath, ...]:
    """The paths of a blueprint, of which the first is the main one.

    Whether each ``path`` is the id of one is for ``validate_arch_spec`` to say.
    """
    paths: dict[str, FlowPath] = {}
    for item, label in _items(
        spec, "paths", ARCH_FILENAME, tuple(FlowPath.__dataclass_fields__), _MAX_PATHS
    ):
        path_id = _new_id(item, label, paths)
        paths[path_id] = FlowPath(
            path_id, as_text(item.get("name"), f"name of {label}", _MAX_PATH_NAME)
        )
    return tuple(paths.values())


def flow_from_blueprint(flow: dict) -> FlowchartDiagram:
    """The flow of a blueprint with its detail charts.

    Whether each ``opens`` is the id of one is for ``validate_arch_spec`` to say.
    """
    where = f"flow in {ARCH_FILENAME}"
    main = _flowchart(flow, where, ())
    known = {node.id for node in main.nodes}
    details: dict[str, DetailChart] = {}
    keys = ("id", "title", "nodes", "edges", "note", "path")
    for item, label in _items(flow, "details", where, keys, _MAX_DETAILS):
        chart_id = _new_id(item, label, details)
        title = as_text(item.get("title"), f"title of {label}", _MAX_DETAIL_TITLE)
        if "edges" not in item:
            raise ValueError(f"{label} has no edges")
        diagram = _flowchart(item, label, known)
        known.update(node.id for node in diagram.nodes)
        details[chart_id] = DetailChart(chart_id, title, diagram, _optional(item, "path", label))
    return replace(main, details=tuple(details.values()))


def _flowchart(flow: dict, where: str, known: Collection[str]) -> FlowchartDiagram:
    """One chart of the flow, where the nodes of the others have the ids ``known``."""
    nodes: dict[str, FlowNode] = {}
    for item, label in _items(
        flow, "nodes", where, tuple(FlowNode.__dataclass_fields__), _MAX_NODES
    ):
        node_id = _new_id(item, label, {*known, *nodes})
        can_fail = item.get("can_fail")
        if "can_fail" in item and not isinstance(can_fail, bool):
            raise ValueError(f"can_fail of {label} must be true or false: {can_fail!r}")
        kind = _choice(item, "kind", label, "step", FLOW_NODE_KINDS)
        opens = _optional(item, "opens", label)
        if opens and kind != "step":
            raise ValueError(f"opens of {label} is only for the kind 'step', not {kind!r}")
        nodes[node_id] = FlowNode(
            node_id,
            as_text(item.get("label"), f"label of {label}", SENTENCE_CHARS),
            _optional(item, "subtitle", label),
            kind,
            _optional(item, "area", label),
            _optional(item, "bypass", label),
            _choice(item, "actor", label, "system", FLOW_ACTORS),
            can_fail,
            opens,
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
                _optional(item, "path", label),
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
            important=_flag(item, "important", label),
        )
        for item, label in _items(
            spec, "omitted", where, tuple(Omission.__dataclass_fields__), _MAX_OMISSIONS
        )
    ]
    important = sum(omission.important for omission in omitted)
    if important > _MAX_IMPORTANT:
        raise ValueError(
            f"omitted in {where} has {important} important items; at most {_MAX_IMPORTANT} can be"
        )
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


def _flag(item: dict, key: str, label: str) -> bool:
    value = item.get(key, False)
    if not isinstance(value, bool):
        raise ValueError(f"{key} of {label} must be true or false: {value!r}")
    return value


# -- Optional diagrams -----------------------------------------------------


def _section(spec: object, key: str, allowed: Sequence[str]) -> tuple[dict, str]:
    """``spec``, which a blueprint has at ``key``, and a description of it for messages."""
    where = f"{key} in {ARCH_FILENAME}"
    return as_object(spec, where, allowed), where


def _required(item: dict, key: str, where: str) -> str:
    return as_text(item.get(key), f"{key} of {where}", SENTENCE_CHARS)


def _ref(item: dict, key: str, where: str, known: Collection[str], what: str) -> str:
    value = item.get(key)
    if not isinstance(value, str) or value not in known:
        raise ValueError(f"{key} of {where} is an unknown {what}: {value!r}")
    return value


def _count(item: dict, key: str, where: str, at_most: int) -> int:
    value = item.get(key, 0)
    if type(value) is not int or not 0 <= value <= at_most:
        raise ValueError(f"{key} of {where} must be a whole number from 0 to {at_most}: {value!r}")
    return value


def _strings(item: dict, key: str, where: str, at_most: int) -> tuple[str, ...]:
    values = as_list(item.get(key, []), f"{key} of {where}")
    if len(values) > at_most:
        raise ValueError(f"{where} has more than {at_most} {key}")
    return tuple(as_text(value, f"an item of {key} of {where}", SENTENCE_CHARS) for value in values)


def swimlane_from_blueprint(spec: dict) -> SwimlaneDiagram:
    """The swimlane in ``spec``, the section ``swimlane`` of a blueprint."""
    data, where = _section(spec, "swimlane", ("lanes", "steps", "edges", "orientation", "note"))
    lanes: dict[str, SwimlaneLane] = {}
    for item, label in _items(data, "lanes", where, ("id", "label"), _MAX_NODES):
        lane_id = _new_id(item, label, lanes)
        lanes[lane_id] = SwimlaneLane(lane_id, _required(item, "label", label))
    steps: dict[str, SwimlaneStep] = {}
    keys = tuple(SwimlaneStep.__dataclass_fields__)
    for item, label in _items(data, "steps", where, keys, _MAX_NODES):
        step_id = _new_id(item, label, steps)
        steps[step_id] = SwimlaneStep(
            step_id,
            _ref(item, "lane", label, lanes, "lane"),
            _required(item, "label", label),
            _optional(item, "subtitle", label),
            _optional(item, "area", label),
            _flag(item, "focal", label),
        )
    if not lanes or not steps:
        raise ValueError(f"lanes and steps of {where} must not be empty")
    edges = []
    keys = tuple(SwimlaneEdge.__dataclass_fields__)
    for item, label in _items(data, "edges", where, keys, _MAX_EDGES):
        source = _ref(item, "source", label, steps, "step")
        target = _ref(item, "target", label, steps, "step")
        if source == target:
            raise ValueError(f"{label} connects {source!r} to itself")
        edges.append(
            SwimlaneEdge(
                source,
                target,
                _optional(item, "label", label),
                _choice(item, "kind", label, "normal", SWIMLANE_EDGE_KINDS),
            )
        )
    return SwimlaneDiagram(
        tuple(lanes.values()),
        tuple(steps.values()),
        tuple(edges),
        _choice(data, "orientation", where, "horizontal", SWIMLANE_ORIENTATIONS),
        _optional(data, "note", where),
    )


def _messages(data: dict, where: str, actors: Collection[str]) -> tuple[SequenceMessage, ...]:
    keys = tuple(SequenceMessage.__dataclass_fields__)
    return tuple(
        SequenceMessage(
            _ref(item, "source", label, actors, "actor"),
            _ref(item, "target", label, actors, "actor"),
            _required(item, "label", label),
            _choice(item, "kind", label, "sync", SEQUENCE_MESSAGE_KINDS),
            _flag(item, "activate", label),
        )
        for item, label in _items(data, "messages", where, keys, _MAX_EDGES)
    )


def sequence_from_blueprint(spec: dict) -> SequenceDiagram:
    """The sequence in ``spec``, the section ``sequence`` of a blueprint."""
    data, where = _section(spec, "sequence", ("actors", "messages", "fragments", "note"))
    actors: dict[str, SequenceActor] = {}
    keys = tuple(SequenceActor.__dataclass_fields__)
    for item, label in _items(data, "actors", where, keys, _MAX_NODES):
        actor_id = _new_id(item, label, actors)
        actors[actor_id] = SequenceActor(
            actor_id,
            _required(item, "label", label),
            _optional(item, "subtitle", label),
            _optional(item, "area", label),
            _flag(item, "focal", label),
        )
    if not actors:
        raise ValueError(f"actors of {where} must not be empty")
    messages = _messages(data, where, actors)

    fragments = []
    keys = tuple(SequenceFragment.__dataclass_fields__)
    for item, label in _items(data, "fragments", where, keys, _MAX_FRAGMENTS):
        if "operator" not in item:
            raise ValueError(f"{label} has no operator")
        operator = _choice(item, "operator", label, "", SEQUENCE_FRAGMENT_OPERATORS)
        regions = []
        for region, name in _items(item, "regions", label, ("guard", "messages"), 2):
            inner = _messages(region, name, actors)
            if not inner:
                raise ValueError(f"messages of {name} must not be empty")
            regions.append(SequenceFragmentRegion(_required(region, "guard", name), inner))
        if not regions or (operator != "alt" and len(regions) != 1):
            wanted = "1 or 2 regions" if operator == "alt" else "exactly 1 region"
            raise ValueError(f"{label} needs {wanted} for {operator!r}, not {len(regions)}")
        after = _count(item, "after_message", label, len(messages))
        fragments.append(SequenceFragment(operator, tuple(regions), after))
    if not messages and not fragments:
        raise ValueError(f"{where} has no messages")
    return SequenceDiagram(
        tuple(actors.values()), messages, tuple(fragments), _optional(data, "note", where)
    )


def data_model_from_blueprint(spec: dict) -> DataModelDiagram:
    """The entity-relationship model in ``spec``, the section ``data_model`` of a blueprint."""
    data, where = _section(spec, "data_model", ("entities", "relations", "note"))
    entities: dict[str, DataModelEntity] = {}
    keys = tuple(DataModelEntity.__dataclass_fields__)
    for item, label in _items(data, "entities", where, keys, _MAX_NODES):
        entity_id = _new_id(item, label, entities)
        fields: dict[str, DataModelField] = {}
        field_keys = tuple(DataModelField.__dataclass_fields__)
        for field, name in _items(item, "fields", label, field_keys, _MAX_FIELDS):
            field_name = _required(field, "name", name)
            if field_name in fields:
                raise ValueError(f"{name} repeats the name {field_name!r}")
            fields[field_name] = DataModelField(
                field_name,
                _choice(field, "role", name, "attribute", ER_FIELD_ROLES),
                _optional(field, "type_hint", name),
            )
        entities[entity_id] = DataModelEntity(
            entity_id,
            _required(item, "name", label),
            tuple(fields.values()),
            _flag(item, "focal", label),
            _optional(item, "area", label),
        )
    if not entities:
        raise ValueError(f"entities of {where} must not be empty")

    def cardinality(item: dict, key: str, label: str, default: str) -> str:
        return as_text(item.get(key, default), f"{key} of {label}", _MAX_CARDINALITY)

    keys = tuple(DataModelRelation.__dataclass_fields__)
    relations = tuple(
        DataModelRelation(
            _ref(item, "source", label, entities, "entity"),
            _ref(item, "target", label, entities, "entity"),
            cardinality(item, "source_cardinality", label, "1"),
            cardinality(item, "target_cardinality", label, "N"),
            _optional(item, "label", label),
        )
        for item, label in _items(data, "relations", where, keys, _MAX_EDGES)
    )
    return DataModelDiagram(tuple(entities.values()), relations, _optional(data, "note", where))


def _columns(table: dict, where: str) -> tuple[DbColumn, ...]:
    columns: dict[str, DbColumn] = {}
    keys = tuple(DbColumn.__dataclass_fields__)
    for item, label in _items(table, "columns", where, keys, _MAX_FIELDS):
        name = _required(item, "name", label)
        if name in columns:
            raise ValueError(f"{label} repeats the name {name!r}")
        constraints = _strings(item, "constraints", label, len(DB_CONSTRAINTS))
        for constraint in constraints:
            if constraint not in DB_CONSTRAINTS:
                raise ValueError(
                    f"constraint of {label} is unknown: {constraint!r}; "
                    f"valid: {', '.join(DB_CONSTRAINTS)}"
                )
        if len(set(constraints)) != len(constraints):
            raise ValueError(f"{label} repeats a constraint")
        columns[name] = DbColumn(name, _required(item, "sql_type", label), constraints)
    if not columns:
        raise ValueError(f"columns of {where} must not be empty")
    return tuple(columns.values())


def db_schema_from_blueprint(spec: dict) -> DbSchemaDiagram:
    """The database schema in ``spec``, the section ``db_schema`` of a blueprint."""
    data, where = _section(spec, "db_schema", ("tables", "foreign_keys", "note"))
    tables: dict[str, DbTable] = {}
    keys = tuple(DbTable.__dataclass_fields__)
    for item, label in _items(data, "tables", where, keys, _MAX_NODES):
        table_id = _new_id(item, label, tables)
        tables[table_id] = DbTable(
            table_id,
            _required(item, "name", label),
            _columns(item, label),
            _optional(item, "schema", label),
            _strings(item, "indexes", label, _MAX_INDEXES),
            _count(item, "hidden_columns", label, _MAX_HIDDEN_COLUMNS),
        )
    if not tables:
        raise ValueError(f"tables of {where} must not be empty")

    columns = {key: {column.name for column in table.columns} for key, table in tables.items()}
    foreign_keys = []
    keys = tuple(DbForeignKey.__dataclass_fields__)
    for item, label in _items(data, "foreign_keys", where, keys, _MAX_EDGES):
        source = _ref(item, "source_table", label, tables, "table")
        target = _ref(item, "target_table", label, tables, "table")
        foreign_keys.append(
            DbForeignKey(
                source,
                _ref(item, "source_column", label, columns[source], "column"),
                target,
                _ref(item, "target_column", label, columns[target], "column"),
                _choice(item, "on_delete", label, "", DB_ON_DELETE),
            )
        )
    return DbSchemaDiagram(
        tuple(tables.values()), tuple(foreign_keys), _optional(data, "note", where)
    )


def _check_one_focal(flags: Iterable[bool], what: str, where: str) -> None:
    count = sum(flags)
    if count > 1:
        raise ValueError(f"{where} has {count} focal {what}; at most 1 can be")


def state_machine_from_blueprint(section: dict) -> StateMachineDiagram:
    """The state machine in ``section``, the section ``state_machine`` of a blueprint."""
    allowed = (
        "states",
        "transitions",
        "initial",
        "terminals",
        "direction",
        "global_note",
        "note",
    )
    data, where = _section(section, "state_machine", allowed)
    states: dict[str, StateNode] = {}
    keys = tuple(StateNode.__dataclass_fields__)
    for item, label in _items(data, "states", where, keys, _MAX_NODES):
        state_id = _new_id(item, label, states)
        states[state_id] = StateNode(
            state_id,
            _required(item, "label", label),
            _optional(item, "subtitle", label),
            _choice(item, "kind", label, "normal", STATE_KINDS),
            _optional(item, "area", label),
        )
    if not states:
        raise ValueError(f"states of {where} must not be empty")
    keys = tuple(StateTransition.__dataclass_fields__)
    transitions = tuple(
        StateTransition(
            _ref(item, "source", label, states, "state"),
            _ref(item, "target", label, states, "state"),
            _optional(item, "event", label),
            _optional(item, "guard", label),
            _optional(item, "action", label),
            _flag(item, "focal", label),
        )
        for item, label in _items(data, "transitions", where, keys, _MAX_EDGES)
    )
    initial = _optional(data, "initial", where)
    if initial and initial not in states:
        raise ValueError(f"initial of {where} is an unknown state: {initial!r}")
    terminals = _strings(data, "terminals", where, _MAX_NODES)
    for terminal in terminals:
        if terminal not in states:
            raise ValueError(f"terminals of {where} has an unknown state: {terminal!r}")
    if len(set(terminals)) != len(terminals):
        raise ValueError(f"terminals of {where} repeats a state")
    return StateMachineDiagram(
        tuple(states.values()),
        transitions,
        initial,
        terminals,
        _choice(data, "direction", where, "lr", STATE_DIRECTIONS),
        _optional(data, "global_note", where),
        _optional(data, "note", where),
    )


def service_blueprint_from_blueprint(section: dict) -> ServiceBlueprintDiagram:
    """The service blueprint in ``section``, the section ``service_blueprint`` of a blueprint."""
    data, where = _section(section, "service_blueprint", ("stages", "cells", "note"))
    stages: dict[str, ServiceBlueprintStage] = {}
    for item, label in _items(data, "stages", where, ("id", "label"), _MAX_NODES):
        stage_id = _new_id(item, label, stages)
        stages[stage_id] = ServiceBlueprintStage(stage_id, _required(item, "label", label))
    if not stages:
        raise ValueError(f"stages of {where} must not be empty")
    cells: dict[tuple[str, str], ServiceBlueprintCell] = {}
    keys = tuple(ServiceBlueprintCell.__dataclass_fields__)
    for item, label in _items(data, "cells", where, keys, _MAX_CELLS):
        stage = _ref(item, "stage", label, stages, "stage")
        layer = _ref(item, "layer", label, SERVICE_BLUEPRINT_LAYERS, "layer")
        if (stage, layer) in cells:
            raise ValueError(f"{label} repeats the layer {layer!r} of the stage {stage!r}")
        cells[stage, layer] = ServiceBlueprintCell(
            stage,
            layer,
            _required(item, "name", label),
            _optional(item, "detail", label),
            _flag(item, "focal", label),
        )
    for stage in stages:
        missing = [name for name in SERVICE_BLUEPRINT_REQUIRED_LAYERS if (stage, name) not in cells]
        if missing:
            raise ValueError(
                f"stage {stage!r} of {where} has no cell in the required layers: "
                f"{', '.join(missing)}"
            )
    _check_one_focal((cell.focal for cell in cells.values()), "cells", where)
    return ServiceBlueprintDiagram(
        tuple(stages.values()), tuple(cells.values()), _optional(data, "note", where)
    )


def layers_from_blueprint(section: dict) -> LayerStackDiagram:
    """The layer stack in ``section``, the section ``layers`` of a blueprint."""
    data, where = _section(section, "layers", ("layers", "direction", "direction_label", "note"))
    layers: dict[str, LayerBand] = {}
    keys = tuple(LayerBand.__dataclass_fields__)
    for item, label in _items(data, "layers", where, keys, _MAX_NODES):
        layer_id = _new_id(item, label, layers)
        layers[layer_id] = LayerBand(
            layer_id,
            _required(item, "tag", label),
            _required(item, "name", label),
            _optional(item, "sublabel", label),
            _flag(item, "focal", label),
            _optional(item, "area", label),
        )
    if len(layers) < _MIN_LAYERS:
        raise ValueError(f"{where} needs at least {_MIN_LAYERS} layers, not {len(layers)}")
    _check_one_focal((layer.focal for layer in layers.values()), "layers", where)
    return LayerStackDiagram(
        tuple(layers.values()),
        _choice(data, "direction", where, "", LAYER_DIRECTIONS),
        _optional(data, "direction_label", where),
        _optional(data, "note", where),
    )
