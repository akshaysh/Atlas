"""What the reports of a repository are made from.

``load_content`` analyzes the repository and applies the overrides of a session: excluded
paths are left out as if they did not exist, and areas get their new names.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

from atlas.analysis.analyzer import _cycles, analyze_repo
from atlas.analysis.models import RepoGraph
from atlas.analysis.system_map import (
    STORY_FILENAME,
    Band,
    SystemMap,
    _automatic_scope,
    _matches,
    _named_scope,
    build_map,
    load_map_files,
)
from atlas.analysis.views import AtlasViews, build_atlas_views
from atlas.blueprint.spec import load_arch_spec
from atlas.common.checks import as_list, as_object
from atlas.common.files import read_pyproject, resolve_local
from atlas.common.git import read_commit
from atlas.project.brief import AREA_PREFIX, AtlasBrief
from atlas.project.session import MAIN_ROUTE, AtlasSession, SessionOverrides, _story


@dataclass(frozen=True)
class Origin:
    """What is known about the source of the diagrams, besides who wrote the blueprint."""

    valid: bool | None = None  # whether the blueprint has no error; None if nobody checked
    commit: str = ""  # see ``read_commit``


@dataclass(frozen=True)
class AtlasContent:
    """What all reports and figures of a repository are made from."""

    graph: RepoGraph
    system_map: SystemMap
    brief: AtlasBrief
    views: AtlasViews
    arch_spec: dict | None
    origin: Origin = Origin()


def load_content(
    repo: Path,
    *,
    brief: AtlasBrief,
    max_depth: int = 4,
    detail: str = "overview",
    expand: Sequence[str] = (),
    session: AtlasSession | None = None,
    arch_spec: dict | None = None,
    graph: RepoGraph | None = None,
) -> AtlasContent:
    """Analyze a repository, with the settings of ``build_atlas``.

    The blueprint is checked against the code, but one with errors is no error here:
    ``origin`` tells, for the reports to say so.
    """
    # It imports this module.
    from atlas.blueprint.validation import _with_new_names, validate_arch_spec

    overrides = SessionOverrides() if session is None else session.overrides
    arch_spec = load_arch_spec(repo) if arch_spec is None else as_object(arch_spec, "the blueprint")
    raw = analyze_repo(repo, max_depth=max_depth) if graph is None else graph
    graph, system_map, story = mapped_repo(repo, raw, session, detail=detail, expand=expand)
    steps = _main_route_steps(story)
    renames = dict(overrides.rename_areas)
    names = [area.name for area in system_map.areas]

    def known(name: str, what: str) -> str:
        name = name if name in names else renames.get(name, name)
        if name not in names:
            raise ValueError(
                f"{what} is an unknown area: {name!r}; valid: {', '.join(names) or 'none'}"
            )
        return name

    if overrides.focus_area is not None:
        system_map = replace(system_map, focus=known(overrides.focus_area, "focus"))
    scoped = scoped_area(brief)
    if scoped is not None:
        brief = replace(brief, scope=AREA_PREFIX + known(scoped, "scope"))
    views = build_atlas_views(graph, system_map, brief=brief, story={"main_route": steps})
    valid = (
        None
        if arch_spec is None
        else validate_arch_spec(repo, arch_spec, session=session, graph=raw).valid
    )
    return AtlasContent(
        graph,
        system_map,
        brief,
        views,
        None if arch_spec is None else _with_new_names(arch_spec, renames),
        Origin(valid, read_commit(repo)),
    )


def mapped_repo(
    repo: Path,
    graph: RepoGraph,
    session: AtlasSession | None = None,
    *,
    detail: str = "overview",
    expand: Sequence[str] = (),
) -> tuple[RepoGraph, SystemMap, dict]:
    """``graph``, which is that of ``repo``, and its map as the reports show them.

    The overrides of ``session`` are applied, also to the story, which is returned too.
    """
    overrides = SessionOverrides() if session is None else session.overrides
    areas, story = load_map_files(repo)
    told = _story(overrides, story or {})
    # The map does not know the main route, which only the views use.
    story = {key: value for key, value in told.items() if key != "main_route"}
    if overrides.exclude_paths:
        build_map(graph, areas=areas, story=story)  # check the files before changing them
        graph = _without(graph, overrides.exclude_paths)
        areas, story = _pruned(graph, areas, story)

    originals = original_names(session)
    system_map = build_map(
        graph,
        areas=areas,
        story=story,
        detail=detail,
        expand=[
            originals.get(name, name) for name in ((expand,) if isinstance(expand, str) else expand)
        ],
    )
    return graph, _renamed(system_map, dict(overrides.rename_areas)), told


def original_names(session: AtlasSession | None) -> dict[str, str]:
    """The own name of each area that ``session`` renames, by the name that it gives it."""
    return (
        {}
        if session is None
        else {new: old for old, new in dict(session.overrides.rename_areas).items()}
    )


def scoped_area(brief: AtlasBrief) -> str | None:
    """The area that is the brief's scope, if one is."""
    if brief.scope.startswith(AREA_PREFIX):
        return brief.scope.removeprefix(AREA_PREFIX)
    return None


def _main_route_steps(story: dict) -> object:
    """The steps of the main route, as ``build_atlas_views`` reads them.

    They are the story's ``main_route``, else they come from its ``routes``: the one
    with the title "Main route", which a session exports, else the first one.
    """
    if story.get("main_route"):
        return story["main_route"]
    where = f"routes in {STORY_FILENAME}"
    routes = [
        as_object(route, f"route of {where}") for route in as_list(story.get("routes", []), where)
    ]
    if not routes:
        return None
    route = next((r for r in routes if r.get("title") == MAIN_ROUTE), routes[0])
    back = {
        item.get("from"): item.get("to")
        for item in (
            as_object(item, f"goes_back of {where}")
            for item in as_list(route.get("goes_back", []), f"goes_back of {where}")
        )
        if isinstance(item.get("from"), str)
    }
    steps = []
    for step in as_list(route.get("steps", []), f"steps of {where}"):
        step = as_object(step, f"step of {where}")
        label = step.get("label", step.get("name"))
        steps.append(
            {
                "label": label,
                "detail": step.get("detail", step.get("role", "")),
                "stop": step.get("stop", step.get("can_end_as", "")),
                "loop": step.get("loop", back.get(label, "") if isinstance(label, str) else ""),
            }
        )
    return steps


def is_within(path: str, excluded: str) -> bool:
    """Whether ``path`` is the file or folder ``excluded`` of a session, or in that folder."""
    wanted = PurePosixPath(excluded.replace("\\", "/")).as_posix()
    return path == wanted or path.startswith(f"{wanted}/")


def _without(graph: RepoGraph, paths: Iterable[str]) -> RepoGraph:
    """``graph`` as it would be without the files and folders at ``paths``."""
    everything = {m.path for m in graph.modules} | {e.path for e in graph.parse_errors}
    excluded: set[str] = set()
    for path in paths:
        found = {p for p in everything if is_within(p, path)}
        if not found:
            raise ValueError(f"excluded path matches no Python file: {path!r}")
        excluded |= found

    modules = tuple(m for m in graph.modules if m.path not in excluded)
    gone = {m.name for m in graph.modules if m.path in excluded}
    dependencies = tuple(d for d in graph.dependencies if not gone & {d.source, d.target})
    # Deleting modules cannot create new cycles; restrict to prior cycle members so
    # lazy / TYPE_CHECKING imports never resurrect excluded cycles.
    cyclic = {name for cycle in graph.cycles for name in cycle} - gone
    return replace(
        graph,
        modules=modules,
        dependencies=dependencies,
        cycles=_cycles(
            {m.name: m for m in modules if m.name in cyclic},
            {
                (d.source, d.target)
                for d in dependencies
                if d.source in cyclic and d.target in cyclic
            },
        ),
        flows=tuple(
            replace(
                flow,
                steps=tuple(step for step in flow.steps if step.rpartition(":")[0] not in gone),
            )
            for flow in graph.flows
            if flow.module not in gone
        ),
        parse_errors=tuple(e for e in graph.parse_errors if e.path not in excluded),
    )


def _pruned(graph: RepoGraph, areas: dict | None, story: dict) -> tuple[dict | None, dict]:
    """``areas`` and ``story``, which are valid, without what ``graph`` lacks."""
    if areas is None:
        files = {file.path for file in _automatic_scope(graph)[1]}
    else:
        files = {file.path for file in _named_scope(graph, areas["scope"])[1]}
        # A file belongs to the longest path that matches it.
        listed = [path for area in areas["areas"] for path in area["paths"]]
        used = {
            max((p for p in listed if _matches(p, file)), key=len, default="") for file in files
        }
        areas = {
            **areas,
            "areas": [
                {
                    **area,
                    "paths": [p for p in area["paths"] if any(_matches(p, file) for file in files)],
                }
                for area in areas["areas"]
                if used.intersection(area["paths"])
            ],
        }
    names = {area.name for area in build_map(graph, areas=areas).areas}
    story = dict(story)
    if "areas" in story:
        story["areas"] = [area for area in story["areas"] if area["name"] in names]
    if story.get("focus") not in names:
        story.pop("focus", None)
    if "show" in story:
        story["show"] = [path for path in story["show"] if path in files]
    return areas, story


def _renamed(system_map: SystemMap, renames: dict[str, str]) -> SystemMap:
    """``system_map`` with other names for its areas."""
    names = [area.name for area in system_map.areas]
    for old in renames:
        if old not in names:
            raise ValueError(
                f"cannot rename unknown area {old!r}; valid: {', '.join(names) or 'none'}"
            )

    def new(name: str) -> str:
        return renames.get(name, name)

    def each(group: Iterable[str]) -> tuple[str, ...]:
        return tuple(map(new, group))

    if len(set(each(names))) < len(names):
        raise ValueError(f"renamed areas must have different names: {', '.join(each(names))}")
    return replace(
        system_map,
        focus=None if system_map.focus is None else new(system_map.focus),
        tangles=tuple(map(each, system_map.tangles)),
        bands=tuple(
            Band(band.name, band.note, tuple(map(each, band.rows))) for band in system_map.bands
        ),
        foundations=each(system_map.foundations),
        areas=tuple(replace(area, name=new(area.name)) for area in system_map.areas),
        connections=tuple(
            replace(c, source=new(c.source), target=new(c.target)) for c in system_map.connections
        ),
    )


def renamed_links(arch_spec: dict | None, renames: dict[str, str]) -> dict | None:
    """``arch_spec`` with other names for the areas that it links to.

    What is not valid is left as it is, for whoever checks the blueprint. The detail charts of
    the flow are too: ``validation._with_new_names`` covers them.
    """
    if not isinstance(arch_spec, dict) or not renames:
        return arch_spec

    def renamed(diagram: object) -> object:
        if not isinstance(diagram, dict) or not isinstance(diagram.get("nodes"), list):
            return diagram
        return {
            **diagram,
            "nodes": [
                (
                    {**node, "area": renames.get(node["area"], node["area"])}
                    if isinstance(node, dict) and isinstance(node.get("area"), str)
                    else node
                )
                for node in diagram["nodes"]
            ],
        }

    spec = renamed(arch_spec)
    assert isinstance(spec, dict)
    return {**spec, "flow": renamed(spec["flow"])} if "flow" in spec else spec


def pyproject_of(repo_root: str | Path) -> dict:
    """The ``[project]`` table of a repository that may be reached through a link."""
    try:
        root = resolve_local(Path(repo_root))
    except (OSError, ValueError):
        return {}
    return read_pyproject(root)
