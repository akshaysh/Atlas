"""Folio: editorial rendering and design.

One place to import from for the design profiles, the diagrams, the finished reports
and the static figures.
Nothing is implemented here, and nothing here prints, asks or exits.
"""

from __future__ import annotations

from atlas.output.arch_view import build_architecture_diagram, render_architecture_panel

# Not in ``__all__``, as below.
from atlas.output.data_model_view import build_data_model_diagram as build_data_model_diagram
from atlas.output.data_model_view import render_data_model_panel as render_data_model_panel
from atlas.output.db_schema_view import build_db_schema_diagram as build_db_schema_diagram
from atlas.output.db_schema_view import render_db_schema_panel as render_db_schema_panel
from atlas.output.design import (
    BUILTIN_PRESETS,
    DEFAULT_PRESET,
    DesignProfile,
    load_profile,
    render_style_guide_md,
    render_tokens_css,
)

# The names of the export are not in ``__all__``, whose list of names is fixed.
from atlas.output.export import ExportError as ExportError
from atlas.output.export import export_static_artifacts as export_static_artifacts
from atlas.output.export import find_headless_browser as find_headless_browser
from atlas.output.export import resolve_svg_standalone as resolve_svg_standalone
from atlas.output.flow_view import build_flowchart, render_flowchart_panel
from atlas.output.html_report import render_html

# Not in ``__all__``, as below.
from atlas.output.layers_view import build_layer_stack_diagram as build_layer_stack_diagram
from atlas.output.layers_view import render_layer_stack_panel as render_layer_stack_panel
from atlas.output.markdown import render_markdown
from atlas.output.reports import build_atlas

# Not in ``__all__`` either.
from atlas.output.sequence_view import build_sequence_diagram as build_sequence_diagram
from atlas.output.sequence_view import render_sequence_panel as render_sequence_panel
from atlas.output.service_blueprint_view import (
    build_service_blueprint_diagram as build_service_blueprint_diagram,
)
from atlas.output.service_blueprint_view import (
    render_service_blueprint_panel as render_service_blueprint_panel,
)
from atlas.output.state_view import build_state_machine_diagram as build_state_machine_diagram
from atlas.output.state_view import render_state_machine_panel as render_state_machine_panel
from atlas.output.swimlane_view import build_swimlane_diagram as build_swimlane_diagram
from atlas.output.swimlane_view import render_swimlane_panel as render_swimlane_panel

__all__ = [
    "BUILTIN_PRESETS",
    "DEFAULT_PRESET",
    "DesignProfile",
    "build_architecture_diagram",
    "build_atlas",
    "build_flowchart",
    "load_profile",
    "render_architecture_panel",
    "render_flowchart_panel",
    "render_html",
    "render_markdown",
    "render_style_guide_md",
    "render_tokens_css",
]
