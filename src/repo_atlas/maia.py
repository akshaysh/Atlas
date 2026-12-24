"""Maia: editorial rendering and design.

One place to import from for the design profiles, the diagrams and the finished reports.
Nothing is implemented here, and nothing here prints, asks or exits.
"""
from __future__ import annotations

from repo_atlas.arch_view import build_architecture_diagram, render_architecture_panel
from repo_atlas.design import (
    BUILTIN_PRESETS,
    DEFAULT_PRESET,
    DesignProfile,
    load_profile,
    render_style_guide_md,
    render_tokens_css,
)
from repo_atlas.flow_view import build_flowchart, render_flowchart_panel
from repo_atlas.render import build_atlas, render_html, render_markdown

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
