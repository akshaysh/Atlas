"""Maia: editorial rendering and design.

One place to import from for the design profiles, the diagrams, the finished reports
and the static figures.
Nothing is implemented here, and nothing here prints, asks or exits.
"""

from __future__ import annotations

from repo_atlas.output.arch_view import build_architecture_diagram, render_architecture_panel
from repo_atlas.output.design import (
    BUILTIN_PRESETS,
    DEFAULT_PRESET,
    DesignProfile,
    load_profile,
    render_style_guide_md,
    render_tokens_css,
)

# The names of the export are not in ``__all__``, whose list of names is fixed.
from repo_atlas.output.export import ExportError as ExportError
from repo_atlas.output.export import export_static_artifacts as export_static_artifacts
from repo_atlas.output.export import find_headless_browser as find_headless_browser
from repo_atlas.output.export import resolve_svg_standalone as resolve_svg_standalone
from repo_atlas.output.flow_view import build_flowchart, render_flowchart_panel
from repo_atlas.output.html_report import render_html
from repo_atlas.output.markdown import render_markdown
from repo_atlas.output.reports import build_atlas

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
