"""Datum: validation, linting and sessions.

One place to import from for the brief, the sessions, the style linter and the layout
checker, and ``validate_arch_spec``, which checks whether a blueprint tells the whole story
and not only whether it can be drawn. Nothing here prints, asks or exits.
"""

from __future__ import annotations

from atlas.blueprint.spec import DataModelDiagram as DataModelDiagram
from atlas.blueprint.spec import DataModelEntity as DataModelEntity
from atlas.blueprint.spec import DataModelField as DataModelField
from atlas.blueprint.spec import DataModelRelation as DataModelRelation
from atlas.blueprint.spec import DbColumn as DbColumn
from atlas.blueprint.spec import DbForeignKey as DbForeignKey
from atlas.blueprint.spec import DbSchemaDiagram as DbSchemaDiagram
from atlas.blueprint.spec import DbTable as DbTable
from atlas.blueprint.spec import LayerBand as LayerBand
from atlas.blueprint.spec import LayerStackDiagram as LayerStackDiagram
from atlas.blueprint.spec import SequenceActor as SequenceActor
from atlas.blueprint.spec import SequenceDiagram as SequenceDiagram
from atlas.blueprint.spec import SequenceFragment as SequenceFragment
from atlas.blueprint.spec import SequenceFragmentRegion as SequenceFragmentRegion
from atlas.blueprint.spec import SequenceMessage as SequenceMessage
from atlas.blueprint.spec import ServiceBlueprintCell as ServiceBlueprintCell
from atlas.blueprint.spec import ServiceBlueprintDiagram as ServiceBlueprintDiagram
from atlas.blueprint.spec import ServiceBlueprintStage as ServiceBlueprintStage
from atlas.blueprint.spec import StateMachineDiagram as StateMachineDiagram
from atlas.blueprint.spec import StateNode as StateNode
from atlas.blueprint.spec import StateTransition as StateTransition
from atlas.blueprint.spec import SwimlaneDiagram as SwimlaneDiagram
from atlas.blueprint.spec import SwimlaneEdge as SwimlaneEdge
from atlas.blueprint.spec import SwimlaneLane as SwimlaneLane
from atlas.blueprint.spec import SwimlaneStep as SwimlaneStep
from atlas.blueprint.spec import data_model_from_blueprint as data_model_from_blueprint
from atlas.blueprint.spec import db_schema_from_blueprint as db_schema_from_blueprint
from atlas.blueprint.spec import layers_from_blueprint as layers_from_blueprint
from atlas.blueprint.spec import sequence_from_blueprint as sequence_from_blueprint
from atlas.blueprint.spec import (
    service_blueprint_from_blueprint as service_blueprint_from_blueprint,
)
from atlas.blueprint.spec import state_machine_from_blueprint as state_machine_from_blueprint
from atlas.blueprint.spec import swimlane_from_blueprint as swimlane_from_blueprint
from atlas.blueprint.validation import (
    ArchValidationIssue,
    ArchValidationResult,
    validate_arch_spec,
)
from atlas.output.layout_check import LayoutIssue as LayoutIssue
from atlas.output.layout_check import LayoutReport as LayoutReport
from atlas.output.layout_check import check_layout as check_layout
from atlas.output.style_lint import StyleViolation, lint_artifact, lint_file
from atlas.project.brief import AtlasBrief, load_brief
from atlas.project.session import (
    AtlasSession,
    create_session,
    export_repo_config,
    load_session,
    refine_session,
    save_session,
)

__all__ = [
    "ArchValidationIssue",
    "ArchValidationResult",
    "AtlasBrief",
    "AtlasSession",
    "StyleViolation",
    "create_session",
    "export_repo_config",
    "lint_artifact",
    "lint_file",
    "load_brief",
    "load_session",
    "refine_session",
    "save_session",
    "validate_arch_spec",
]
