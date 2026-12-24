"""From a repository to its reports, in memory."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path

from atlas.output.arch_view import build_architecture_diagram
from atlas.output.design import BUILTIN_PRESETS, PROFILE_FILENAME, DesignProfile, load_profile
from atlas.output.flow_view import build_flowchart
from atlas.output.html_report import render_html
from atlas.output.markdown import render_markdown
from atlas.output.notes import notes_markdown
from atlas.project.brief import AtlasBrief, load_brief
from atlas.project.content import AtlasContent, load_content
from atlas.project.session import AtlasSession


def build_atlas(
    repo_root: Path,
    *,
    brief: AtlasBrief | None = None,
    profile: DesignProfile | None = None,
    max_depth: int = 4,
    detail: str = "overview",
    expand: Sequence[str] = (),
    session: AtlasSession | None = None,
    arch_spec: dict | None = None,
) -> dict[str, str]:
    """Analyze a repository and return its ``graph.json``, ``report.md`` and ``report.html``.

    Nothing is written. The brief is ``brief``, else that of ``session``, else the
    repository's own. The design is ``profile``, else the one that the brief names, else
    the repository's own. The overrides of ``session`` apply to all reports: excluded
    paths are left out as if they did not exist. The architecture and the flow show the
    blueprint ``arch_spec``, which has the format of ``.atlas-arch.json``, else the one in
    the repository's file of that name, which is not read otherwise. An area may be called
    by its own name or by the one that the session gives it. Raises ``ValueError`` for
    invalid settings and ``OSError`` if the repository cannot be read.
    """
    repo = Path(repo_root)
    if brief is None:
        brief = load_brief(repo_root=repo) if session is None else session.brief
    if profile is None:
        profile = atlas_profile(repo, brief)
    content = load_content(
        repo,
        brief=brief,
        max_depth=max_depth,
        detail=detail,
        expand=expand,
        session=session,
        arch_spec=arch_spec,
    )
    return render_reports(content, profile)


def render_reports(content: AtlasContent, profile: DesignProfile) -> dict[str, str]:
    """The files of ``build_atlas`` for ``content``."""
    spec = content.arch_spec
    notes = notes_markdown(
        build_architecture_diagram(content.graph, content.system_map, arch_spec=spec),
        build_flowchart(content.views.main_route, arch_spec=spec),
        spec,
        content.origin,
    )
    return {
        "graph.json": json.dumps(content.graph.to_dict(), indent=2) + "\n",
        "report.md": render_markdown(content.graph, notes),
        "report.html": render_html(
            content.graph,
            profile=profile,
            system_map=content.system_map,
            brief=content.brief,
            views=content.views,
            arch_spec=spec,
            origin=content.origin,
        ),
    }


def atlas_profile(repo: Path, brief: AtlasBrief) -> DesignProfile:
    """The design of ``brief``, whose path is relative to ``repo``, else that of ``repo``."""
    if brief.design in BUILTIN_PRESETS:
        return load_profile(brief.design)
    if brief.design is not None:
        return load_profile(repo / brief.design)
    # Only a repository with a profile needs the loader's stricter path checks,
    # which reject network locations.
    if os.path.lexists(repo / PROFILE_FILENAME):
        return load_profile(repo_root=repo)
    return load_profile()
