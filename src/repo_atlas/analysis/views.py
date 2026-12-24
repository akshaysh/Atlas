"""The content of the atlas's tabs, each of which answers one question of a reader.

Like ``system_map``, this module decides what the tabs say and never how they
look. Everything comes from the graph and its map, except for the steps of a main
route that a story gives. Paths are relative to the repository, and modules go by
their names in the graph.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from dataclasses import asdict, dataclass

from repo_atlas.analysis.models import Flow, Module, RepoGraph
from repo_atlas.analysis.system_map import (
    STORY_FILENAME,
    SystemMap,
    _automatic_scope,
    _count_imports,
    _File,
    _files_in,
    _Group,
    _is_test,
    _matches,
)
from repo_atlas.common.checks import SENTENCE_CHARS, as_list, as_object, as_text, optional_text
from repo_atlas.project.brief import AtlasBrief

_MAX_ROUTE_STEPS = 8
_TEST_FILES = {"test.py", "tests.py"}
_DOC_FOLDERS = {"doc", "docs"}
_UNUSED_NOTE = (
    "No file in the repository imports these with an import statement. They may still be "
    "in use: dynamic imports (such as importlib or plugins), scripts declared in the "
    "packaging, other repositories, and files that could not be read are not seen here. "
    "Python also runs a package's __init__.py whenever a module inside it is imported."
)


@dataclass(frozen=True)
class FactsSummary:
    """The numbers of the map, so that the two always agree."""

    areas: int
    files: int
    lines: int
    tangles: int  # between areas
    parse_errors: int  # as many as HealthView.unreadable lists
    scope: str  # as in AtlasBrief


@dataclass(frozen=True)
class RouteStep:
    label: str
    detail: str = ""
    stop_reason: str = ""  # why the run can end at this step
    loop_to: str = ""  # the step that the run can go back to


@dataclass(frozen=True)
class MainRouteView:
    source: str  # story | automatic
    entrypoints: tuple[str, ...]
    selected: str  # the entrypoint that the steps follow; "" for the steps of a story
    steps: tuple[RouteStep, ...]
    note: str


@dataclass(frozen=True)
class AreaDetailView:
    name: str
    role: str
    file_count: int
    line_count: int
    callers: tuple[tuple[str, int], ...]  # area and number of imports, most first
    files: tuple[dict, ...]  # path, lines, doc
    dependencies: tuple[tuple[str, int], ...]  # area and number of imports, most first


@dataclass(frozen=True)
class HealthView:
    area_tangles: tuple[tuple[str, ...], ...]  # names of areas
    file_cycles: tuple[tuple[str, ...], ...]  # names of modules
    unreadable: tuple[dict, ...]  # path, error
    large_files: tuple[dict, ...]  # path, area, lines
    apparently_unused: tuple[dict, ...]  # path, area, lines
    unused_note: str


@dataclass(frozen=True)
class IndexRow:
    path: str
    name: str
    area: str  # "" for a file that is not on the map
    lines: int
    doc: str
    imports: tuple[str, ...]
    imported_by: tuple[str, ...]
    is_test_or_doc: bool


@dataclass(frozen=True)
class AtlasViews:
    facts: FactsSummary
    main_route: MainRouteView
    areas: tuple[AreaDetailView, ...]
    health: HealthView
    index: tuple[IndexRow, ...]

    def to_dict(self) -> dict:
        """Return a fresh, JSON-serializable dict (tuples become lists)."""
        plain = _plain(asdict(self))
        assert isinstance(plain, dict)
        return plain


def build_atlas_views(
    graph: RepoGraph,
    system_map: SystemMap,
    *,
    brief: AtlasBrief | None = None,
    story: dict | None = None,
    large_file_threshold: int = 400,
) -> AtlasViews:
    """Work out what the tabs say about ``graph`` and the map that was built from it.

    Unless the brief's scope is "full-repo", tests and docs that are not on the map
    are left out of everything but the index, which marks them. The only part of
    ``story`` that is used here is its ``main_route``: a list of steps with a
    ``label`` and optionally a ``detail``, a ``stop`` and a ``loop``. Raises
    ``ValueError`` if that is invalid, or if the map is not one of ``graph``.
    """
    scope = (brief or AtlasBrief()).scope
    area_of = _locate_areas(graph, system_map)
    health = _health(graph, system_map, area_of, scope, large_file_threshold)
    return AtlasViews(
        facts=FactsSummary(
            areas=len(system_map.areas),
            files=sum(area.file_count for area in system_map.areas),
            lines=sum(area.line_count for area in system_map.areas),
            tangles=len(system_map.tangles),
            parse_errors=len(health.unreadable),
            scope=scope,
        ),
        main_route=_main_route(graph, system_map, area_of, scope, story),
        areas=_areas(graph, system_map, area_of),
        health=health,
        index=_index(graph, area_of),
    )


def _plain(value: object) -> object:
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _is_test_or_doc(path: str) -> bool:
    *folders, filename = path.lower().split("/")
    return _is_test(path.lower()) or filename in _TEST_FILES or not _DOC_FOLDERS.isdisjoint(folders)


# -- which files are on the map --------------------------------------------


def _locate_areas(graph: RepoGraph, system_map: SystemMap) -> dict[str, str]:
    """The area of each module on the map, by the module's name.

    The map lists paths relative to its scope but does not say which folder that
    is, so this looks for the folder whose files give the map's own numbers.
    """
    if not system_map.areas:
        return {}
    for files in _possible_scopes(graph, system_map):
        groups = _grouped(files, system_map)
        if groups and _is_same(graph, groups, system_map):
            return {file.module: group.name for group in groups for file in group.files}
    raise ValueError("the system map was not built from this graph")


def _possible_scopes(graph: RepoGraph, system_map: SystemMap) -> Iterator[list[_File]]:
    yield _automatic_scope(graph)[1]
    # Whatever the scope is, the first path of the map is in it.
    some_path = f"/{system_map.areas[0].paths[0]}"
    folders = set()
    for module in graph.modules:
        path = f"/{module.path}"
        start = path.find(some_path)
        while start >= 0:
            folders.add(path[1:start])
            start = path.find(some_path, start + 1)
    # The title is the name of the folder, unless a story gives another one.
    for folder in sorted(folders, key=lambda f: (f.rpartition("/")[2] != system_map.title, f)):
        yield _files_in(graph, folder)


def _grouped(files: list[_File], system_map: SystemMap) -> list[_Group] | None:
    """``files`` by area, or None if one is in no area."""
    groups = [_Group(area.name, list(area.paths)) for area in system_map.areas]
    owners = {path: group for group in groups for path in group.paths}
    for file in files:
        matching = [path for path in owners if _matches(path, file.path)]
        if matching:
            owners[max(matching, key=len)].files.append(file)
        elif file.path != "__init__.py":
            return None
    return groups


def _is_same(graph: RepoGraph, groups: list[_Group], system_map: SystemMap) -> bool:
    return all(
        (len(group.files), group.lines) == (area.file_count, area.line_count)
        for group, area in zip(groups, system_map.areas, strict=False)
    ) and _count_imports(graph, groups) == {
        (c.source, c.target): c.imports for c in system_map.connections
    }


# -- main route ------------------------------------------------------------


def _main_route(
    graph: RepoGraph, system_map: SystemMap, area_of: dict[str, str], scope: str, story: dict | None
) -> MainRouteView:
    paths = {module.name: module.path for module in graph.modules}
    flows = [
        flow
        for flow in graph.flows
        if scope == "full-repo" or not _is_test_or_doc(paths.get(flow.module, ""))
    ]
    names = _flow_names(flows)
    entrypoints = tuple(dict.fromkeys(names))

    told = {} if story is None else as_object(story, STORY_FILENAME)
    where = f"main_route in {STORY_FILENAME}"
    given = told.get("main_route")
    items = [] if given is None else as_list(given, where)
    if items:
        steps = tuple(
            _story_step(item, f"step {number} of {where}")
            for number, item in enumerate(items[:_MAX_ROUTE_STEPS], 1)
        )
        note = f"The steps are described in {STORY_FILENAME}."
        if len(items) > len(steps):
            note += f" Only the first {len(steps)} of {len(items)} are shown."
        return MainRouteView("story", entrypoints, "", steps, note)

    if not flows:
        where = "" if scope == "full-repo" else " outside tests and docs"
        return MainRouteView("automatic", (), "", (), f"No entrypoint was found{where}.")
    routes = [_areas_passed(flow, area_of) for flow in flows]
    # The entrypoint that shows most of the system; the first one on a tie.
    chosen = max(range(len(flows)), key=lambda index: len(routes[index]))
    roles = {area.name: area.role for area in system_map.areas}
    return MainRouteView(
        "automatic",
        entrypoints,
        names[chosen],
        tuple(RouteStep(name, roles[name]) for name in routes[chosen]),
        (
            "The areas that this entrypoint's calls reach, in the order they are first reached, "
            "as far as the code shows."
            if routes[chosen]
            else "No entrypoint's calls reach an area of the map."
        ),
    )


def _flow_names(flows: list[Flow]) -> list[str]:
    """The label of each flow, with its function if several have the same label."""
    counts = Counter(flow.label for flow in flows)
    return [
        flow.label if counts[flow.label] == 1 else f"{flow.label} ({flow.entrypoint})"
        for flow in flows
    ]


def _areas_passed(flow: Flow, area_of: dict[str, str]) -> tuple[str, ...]:
    modules = (step.rpartition(":")[0] for step in (flow.entrypoint, *flow.steps))
    return tuple(dict.fromkeys(area_of[name] for name in modules if name in area_of))


def _story_step(item: object, where: str) -> RouteStep:
    step = as_object(item, where, ("label", "detail", "stop", "loop"))
    return RouteStep(
        label=as_text(step.get("label"), f"label of {where}", SENTENCE_CHARS),
        detail=optional_text(step, "detail", where, SENTENCE_CHARS),
        stop_reason=optional_text(step, "stop", where, SENTENCE_CHARS),
        loop_to=optional_text(step, "loop", where, SENTENCE_CHARS),
    )


# -- areas, health and index -----------------------------------------------


def _areas(
    graph: RepoGraph, system_map: SystemMap, area_of: dict[str, str]
) -> tuple[AreaDetailView, ...]:
    files: dict[str, list[dict]] = {area.name: [] for area in system_map.areas}
    for module in sorted(graph.modules, key=lambda module: module.path):
        if module.name in area_of:
            files[area_of[module.name]].append(
                {"path": module.path, "lines": module.lines, "doc": module.doc}
            )
    # The sort is stable, so areas with equally many imports stay in the map's order.
    connections = sorted(system_map.connections, key=lambda c: -c.imports)
    return tuple(
        AreaDetailView(
            name=area.name,
            role=area.role,
            file_count=area.file_count,
            line_count=area.line_count,
            callers=tuple((c.source, c.imports) for c in connections if c.target == area.name),
            files=tuple(files[area.name]),
            dependencies=tuple((c.target, c.imports) for c in connections if c.source == area.name),
        )
        for area in system_map.areas
    )


def _health(
    graph: RepoGraph,
    system_map: SystemMap,
    area_of: dict[str, str],
    scope: str,
    large_file_threshold: int,
) -> HealthView:
    covered = {
        module.path
        for module in graph.modules
        if scope == "full-repo" or module.name in area_of or not _is_test_or_doc(module.path)
    }
    paths = {module.name: module.path for module in graph.modules}
    mapped = sorted(
        (module for module in graph.modules if module.name in area_of),
        key=lambda module: (-module.lines, module.path),
    )
    used = {d.target for d in graph.dependencies if d.source != d.target}
    used.update(flow.module for flow in graph.flows)

    def entry(module: Module) -> dict:
        return {"path": module.path, "area": area_of[module.name], "lines": module.lines}

    return HealthView(
        area_tangles=system_map.tangles,
        file_cycles=tuple(
            cycle for cycle in graph.cycles if any(paths.get(name) in covered for name in cycle)
        ),
        unreadable=tuple(
            {"path": error.path, "error": error.error}
            for error in graph.parse_errors
            if error.path in covered
        ),
        large_files=tuple(entry(m) for m in mapped if m.lines >= large_file_threshold),
        apparently_unused=tuple(
            entry(m)
            for m in sorted(mapped, key=lambda module: module.path)
            if m.name not in used and not _runs_without_import(m)
        ),
        unused_note=_UNUSED_NOTE,
    )


def _runs_without_import(module: Module) -> bool:
    """Whether something other than an import statement for it runs the module.

    Python runs a ``__main__.py`` as the entrypoint of its package, and test
    runners find their files by name.
    """
    return (
        module.layer == "entrypoint"
        or _is_test_or_doc(module.path)
        or module.path.rpartition("/")[2] == "__main__.py"
    )


def _index(graph: RepoGraph, area_of: dict[str, str]) -> tuple[IndexRow, ...]:
    imports: dict[str, set[str]] = {module.name: set() for module in graph.modules}
    imported_by: dict[str, set[str]] = {module.name: set() for module in graph.modules}
    for dependency in graph.dependencies:
        imports[dependency.source].add(dependency.target)
        imported_by[dependency.target].add(dependency.source)
    return tuple(
        IndexRow(
            path=module.path,
            name=module.name,
            area=area_of.get(module.name, ""),
            lines=module.lines,
            doc=module.doc,
            imports=tuple(sorted(imports[module.name])),
            imported_by=tuple(sorted(imported_by[module.name])),
            is_test_or_doc=_is_test_or_doc(module.path),
        )
        for module in sorted(graph.modules, key=lambda module: module.path)
    )
