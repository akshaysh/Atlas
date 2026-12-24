"""Static analysis of a Python repository using only the stdlib ``ast`` module.

Target code is parsed, never imported or executed. Resolution is conservative:
anything that cannot be determined statically is left out rather than guessed.
"""

from __future__ import annotations

import ast
import fnmatch
import os
import re
import sys
import warnings
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path

from repo_atlas.analysis.models import Dependency, Flow, Module, ParseError, RepoGraph
from repo_atlas.common.files import read_pyproject

# Besides hidden ones, whose names start with a dot.
_SKIP_DIRS = {
    "venv",
    "env",
    "ENV",
    "__pycache__",
    "node_modules",
    "build",
    "dist",
    "site-packages",
    "htmlcov",
}

_HTTP_VERBS = {"get", "post", "put", "delete", "patch", "head", "options", "trace"}
_MULTI_METHOD = {"route", "api_route"}  # methods come from ``methods=``
_ROUTER_NAMES = {"app", "router", "bp", "blueprint"}
_ROUTER_FACTORIES = {"FastAPI", "APIRouter", "Flask", "Blueprint"}
_CLI_DECORATORS = {"command", "group"}
_CLI_FACTORIES = {"Group", "Typer"}

_ENTRY_STEMS = {"main", "cli", "app", "manage", "wsgi", "asgi"}
_LAYER_WORDS = {
    "controller": {
        "controller",
        "controllers",
        "route",
        "routes",
        "router",
        "routers",
        "api",
        "view",
        "views",
        "handler",
        "handlers",
        "endpoints",
    },
    "service": {"service", "services", "usecase", "usecases"},
    "model": {"model", "models", "schema", "schemas", "entity", "entities"},
    "storage": {
        "storage",
        "store",
        "stores",
        "repository",
        "repositories",
        "db",
        "database",
        "dao",
        "persistence",
    },
}

_DOC_CHARS = 120

_FunctionNode = (ast.FunctionDef, ast.AsyncFunctionDef)
_NestedScope = (*_FunctionNode, ast.ClassDef, ast.Lambda)

_DICT_CHANGES = {
    "clear",
    "pop",
    "popitem",
    "setdefault",
    "update",
    "__delitem__",
    "__ior__",
    "__setitem__",
}

# What a name is assigned: an expression, and for a tuple assignment the name's
# position in the tuple and the length of the tuple.
_Value = tuple[ast.expr, tuple[int, int] | None]
_Step = tuple[str, "_Function | None"]  # with the function to expand, if any


@dataclass
class _Source:
    name: str
    path: str
    is_package: bool
    bases: tuple[str, ...]  # dotted prefixes of local import roots, nearest first
    package: str  # top-level package, for grouping
    tree: ast.Module | None = None
    scope: _Scope | None = None
    functions: dict[str, _Function] = field(default_factory=dict)
    classes: dict[str, ast.ClassDef] = field(default_factory=dict)
    exported: frozenset[str] | None = None  # literal ``__all__``, if any
    lines: int = 0
    routers: set[str] = field(default_factory=set)
    has_route_decorators: bool = False
    click_groups: set[str] = field(default_factory=set)
    has_click_decorators: bool = False
    mount_calls: list[ast.Call] = field(default_factory=list)


@dataclass
class _Scope:
    """Name bindings. A binding of ``None`` means "bound to something unknown"."""

    bindings: dict[str, tuple | None] = field(default_factory=dict)
    parent: _Scope | None = None
    stars: list[str] = field(default_factory=list)  # bases of ``import *``
    module: str | None = None  # set on module scopes only

    def lookup(self, name: str) -> tuple[tuple | None, _Scope]:
        scope: _Scope = self
        while name not in scope.bindings and scope.parent is not None:
            scope = scope.parent
        return scope.bindings.get(name), scope


@dataclass
class _Function:
    module: str
    qualname: str
    node: ast.FunctionDef | ast.AsyncFunctionDef
    outer: _Scope
    owner: str | None = None  # qualname of the enclosing class, for methods

    @property
    def ref(self) -> str:
        return f"{self.module}:{self.qualname}"


@dataclass(frozen=True)
class _IgnoreRule:
    """One ``.gitignore`` pattern."""

    negated: bool
    directories_only: bool
    segments: tuple[re.Pattern[str] | None, ...]  # None stands for "**"

    def matches(self, parts: tuple[str, ...], is_dir: bool) -> bool:
        if self.directories_only and not is_dir:
            return False
        reached = {0}  # how many parts the segments so far can have consumed
        last = len(self.segments) - 1
        for index, segment in enumerate(self.segments):
            if segment is None:
                # A trailing "**" matches what is inside a directory, not itself.
                reached = set(range(min(reached) + (index == last), len(parts) + 1))
            else:
                reached = {n + 1 for n in reached if n < len(parts) and segment.match(parts[n])}
            if not reached:
                return False
        return len(parts) in reached


def _ignore_rules(root: Path) -> list[_IgnoreRule]:
    """The rules of the ``.gitignore`` in the folder ``root``, in order."""
    path = root / ".gitignore"
    try:
        # Like git, do not follow a link.
        if path.is_symlink() or not path.is_file():
            return []
        text = path.read_bytes().decode("utf-8-sig", errors="surrogateescape")
    except OSError:
        return []
    rules = (_ignore_rule(line.removesuffix("\r")) for line in text.split("\n"))
    return [rule for rule in rules if rule]


def _ignore_rule(line: str) -> _IgnoreRule | None:
    pattern = line.rstrip(" ")
    if pattern.endswith("\\") and pattern != line:
        pattern += " "  # an escaped trailing space
    if pattern.startswith("#"):
        return None
    negated = pattern.startswith("!")
    pattern = pattern.removeprefix("!")
    directories_only = pattern.endswith("/")
    pattern = pattern.removesuffix("/")
    if not pattern:
        return None
    if "/" in pattern:  # relative to the root
        names = pattern.removeprefix("/").split("/")
        segments = [None if name == "**" else _segment(name) for name in names]
    else:  # a name at any depth
        segments = [None, _segment(pattern)]
    return _IgnoreRule(negated, directories_only, tuple(segments))


def _segment(pattern: str) -> re.Pattern[str]:
    """Compile a pattern for one path component."""
    # fnmatch has no backslash escapes and negates sets with "!" only.
    pattern = re.sub(
        r"\\(.)", lambda m: f"[{m[1]}]" if m[1] in "*?[" else m[1], pattern.replace("[^", "[!")
    )
    return re.compile(fnmatch.translate(pattern))


def _is_ignored_in_levels(
    levels: list[list[_IgnoreRule]], parts: tuple[str, ...], *, is_dir: bool
) -> bool:
    """Whether git ignores a path, by the rules of each folder on the way to it.

    As in git, the last rule of the innermost folder that has a matching one decides.
    """
    for depth in range(len(levels) - 1, -1, -1):
        for rule in reversed(levels[depth]):
            if rule.matches(parts[depth:], is_dir):
                return not rule.negated
    return False


def analyze_repo(repo_root: Path, *, max_depth: int = 4) -> RepoGraph:
    """Analyze the Python sources below ``repo_root``.

    ``max_depth`` bounds how many calls deep each execution flow is traced from
    its entrypoint. Cycles are reported as strongly connected components (the
    sorted names of all mutually dependent modules) of top-level runtime imports.
    Files ignored by ``.gitignore`` files are left out.
    """
    root = Path(repo_root).resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"not a directory: {repo_root}")
    if max_depth < 0:
        raise ValueError("max_depth must be >= 0")
    return _Analyzer(root, max_depth).run()


class _Analyzer:
    def __init__(self, root: Path, max_depth: int) -> None:
        self.root = root
        self.max_depth = max_depth
        self.sources: dict[str, _Source] = {}
        self.errors: list[ParseError] = []
        self.namespaces: set[str] = set()  # every dotted prefix of a module name
        self.changed_tables: set[tuple] = set()  # "table" bindings that code modifies
        self._function_scopes: dict[tuple[int, int], _Scope] = {}
        self._function_calls: dict[tuple[int, int], list[tuple[ast.Call, list[_Step]]]] = {}
        self._own_router_prefixes: dict[tuple[str, str], str] = {}
        self._router_mounts: dict[tuple[str, str], tuple[tuple[str, str] | None, str]] = {}
        self._scripts: dict[tuple[str, str], list[str]] = {}

    def run(self) -> RepoGraph:
        self._discover()
        for name in sorted(self.sources):
            source = self.sources[name]
            if source.tree is not None:
                self._index(source)
        self._find_changed_tables()
        self._find_router_prefixes()
        self._scripts = self._load_scripts()

        modules: list[Module] = []
        edges: set[tuple[str, str]] = set()
        runtime_edges: set[tuple[str, str]] = set()
        flows: list[tuple[Flow, int, Flow]] = []
        for name in sorted(self.sources):
            source = self.sources[name]
            targets, runtime_targets, external = self._imports(source)
            edges.update((name, target) for target in targets if target != name)
            runtime_edges.update((name, target) for target in runtime_targets if target != name)
            routes = self._route_flows(source)
            cli = self._cli_flows(source)
            flows.extend(routes)
            flows.extend(cli)
            modules.append(
                Module(
                    name=name,
                    path=source.path,
                    package=source.package,
                    layer=_layer(source, has_routes=bool(routes), has_cli=bool(cli)),
                    external_imports=tuple(sorted(external)),
                    lines=source.lines,
                    doc=_doc(source.tree),
                )
            )

        return RepoGraph(
            repo_root=self.root.as_posix(),
            modules=tuple(modules),
            dependencies=tuple(Dependency(s, t) for s, t in sorted(edges)),
            cycles=_cycles(self.sources, runtime_edges),
            flows=tuple(flow for _, _, flow in sorted(flows)),
            parse_errors=tuple(sorted(self.errors)),
        )

    # -- discovery ---------------------------------------------------------

    def _discover(self) -> None:
        files: list[Path] = []
        rules_by_dir: dict[tuple[str, ...], list[_IgnoreRule]] = {(): _ignore_rules(self.root)}
        for directory, dirnames, filenames in os.walk(self.root):
            parents = Path(directory).relative_to(self.root).parts
            if parents not in rules_by_dir:
                rules_by_dir[parents] = _ignore_rules(Path(directory))
            levels = [rules_by_dir[parents[:i]] for i in range(len(parents) + 1)]
            dirnames[:] = sorted(
                d
                for d in dirnames
                if d not in _SKIP_DIRS
                and not d.startswith(".")
                and not d.endswith(".egg-info")
                and not _is_ignored_in_levels(levels, (*parents, d), is_dir=True)
            )
            for filename in filenames:
                if not filename.endswith(".py") or _is_ignored_in_levels(
                    levels, (*parents, filename), is_dir=False
                ):
                    continue
                path = Path(directory, filename)
                # Never follow a file symlink that leads out of the repository.
                if path.resolve().is_relative_to(self.root):
                    files.append(path)

        # On a name clash a package beats a module (as in Python), then path order.
        files.sort(key=lambda p: (p.name != "__init__.py", p.relative_to(self.root).as_posix()))
        for path in files:
            self._load(path)
        for name in self.sources:
            parts = name.split(".")
            self.namespaces.update(".".join(parts[:i]) for i in range(1, len(parts) + 1))

    def _load(self, path: Path) -> None:
        relative = path.relative_to(self.root)
        is_package = path.name == "__init__.py"
        directories = relative.parts[:-1]
        # A "src" directory that is not itself a package is an import root.
        start = 0
        for index, part in enumerate(directories):
            if (
                part == "src"
                and not (self.root.joinpath(*directories[: index + 1]) / "__init__.py").is_file()
            ):
                start = index + 1
        name_dirs = list(directories[start:])
        parts = name_dirs if is_package else [*name_dirs, path.stem]
        name = ".".join(parts) or "__init__"
        if name in self.sources:
            name = relative.as_posix()  # shadowed file: keep it, under a unique name

        # Index in ``name_dirs`` of the outermost regular package, if any.
        outermost = next(
            (
                index - start
                for index in range(start, len(directories))
                if (self.root.joinpath(*directories[: index + 1]) / "__init__.py").is_file()
            ),
            None,
        )
        # For namespace packages, group by the top directory.
        package = name_dirs[outermost or 0] if name_dirs else ""

        # A script imports from the first directory above its chain of regular
        # packages; a project's packages import from the parent of the outermost
        # one, even across namespace directories inside it.
        package_depth = 0
        parent = path.parent
        while package_depth < len(name_dirs) and (parent / "__init__.py").is_file():
            package_depth += 1
            parent = parent.parent
        depths = [len(name_dirs) - package_depth]
        if outermost is not None:
            depths.append(outermost)
        bases = tuple(dict.fromkeys(".".join(name_dirs[:depth]) for depth in depths if depth))

        source = _Source(name, relative.as_posix(), is_package, bases, package)
        self.sources[name] = source
        try:
            data = path.read_bytes()
            source.lines = len(data.splitlines())
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                source.tree = ast.parse(data, filename=source.path)
        except SyntaxError as error:
            line = f" (line {error.lineno})" if error.lineno else ""
            self.errors.append(ParseError(source.path, f"SyntaxError: {error.msg}{line}"))
        except OSError as error:
            self.errors.append(ParseError(source.path, f"OSError: {error.strerror}"))
        except (ValueError, RecursionError, MemoryError) as error:
            self.errors.append(ParseError(source.path, f"{type(error).__name__}: {error}"))

    # -- import resolution -------------------------------------------------

    def _find(self, importer: _Source, dotted: str) -> str | None:
        """Return the internal module that ``dotted`` names when seen from ``importer``."""
        if dotted in self.sources:
            return dotted
        if dotted.partition(".")[0] not in sys.stdlib_module_names:
            for base in importer.bases:
                local = f"{base}.{dotted}"
                if local in self.sources:
                    return local
        return None

    def _is_internal(self, importer: _Source, dotted: str) -> bool:
        top = dotted.partition(".")[0]
        if top in self.namespaces:
            return True
        return top not in sys.stdlib_module_names and any(
            f"{base}.{top}" in self.namespaces for base in importer.bases
        )

    def _from_base(self, importer: _Source, node: ast.ImportFrom) -> str | None:
        """Dotted base of a ``from`` import; None if it climbs above the repository."""
        if not node.level:
            return node.module or ""
        package = [] if importer.name == "__init__" else importer.name.split(".")
        if not importer.is_package:
            package = package[:-1]
        keep = len(package) - (node.level - 1)
        # An empty package is only importable if the repository root is itself one.
        if keep < 0 or (keep == 0 and "__init__" not in self.sources):
            return None
        return ".".join([*package[:keep], *([node.module] if node.module else [])])

    def _from_target(self, importer: _Source, base: str, symbol: str) -> tuple[str | None, bool]:
        """Internal module that ``from base import symbol`` depends on.

        The flag is true when ``symbol`` is a submodule. As in Python, a name
        bound by the package initializer wins over a same-named submodule.
        """
        package = self._find(importer, base or "__init__")
        submodule = (
            None if symbol == "*" else self._find(importer, f"{base}.{symbol}" if base else symbol)
        )
        # An initializer importing from itself is how it loads its submodules.
        if submodule and not (
            package and package != importer.name and self._exports(package, symbol)
        ):
            return submodule, True
        return package, False

    def _exports(self, module: str, name: str) -> bool:
        """Whether ``module`` binds ``name`` to something besides its own submodule."""
        source = self.sources[module]
        if source.scope is None:
            return False
        if name not in source.scope.bindings:
            return self._star_source(module, name, set()) is not None
        binding = source.scope.bindings[name]
        if binding and binding[0] == "import":
            dotted = f"{binding[2]}.{binding[3]}" if binding[2] else binding[3]
        elif binding and binding[0] == "module":
            dotted = binding[2]
        else:
            return True
        return self._find(source, dotted) != _child(module, name)

    def _star_source(self, module: str, name: str, seen: set[str]) -> str | None:
        """The internal module whose ``import *`` gives ``module`` the ``name``."""
        seen.add(module)
        source = self.sources[module]
        for base in reversed(source.scope.stars if source.scope else []):
            found = self._find(source, base or "__init__")
            if found is None or found in seen:
                continue
            target = self.sources[found]
            if target.scope is None:
                continue
            public = (
                not name.startswith("_") if target.exported is None else name in target.exported
            )
            if public and (name in target.scope.bindings or self._star_source(found, name, seen)):
                return found
        return None

    def _imports(self, source: _Source) -> tuple[set[str], set[str], set[str]]:
        """Return ``(all_targets, runtime_targets, external)``.

        ``runtime_targets`` excludes imports inside ``if TYPE_CHECKING:`` blocks and
        lazy imports inside functions/lambdas so they do not report false import cycles.
        """
        targets: set[str] = set()
        runtime_targets: set[str] = set()
        external: set[str] = set()
        if source.tree is None:
            return targets, runtime_targets, external

        def unresolved(dotted: str) -> None:
            if dotted and not self._is_internal(source, dotted):
                external.add(dotted.partition(".")[0])

        stack: list[tuple[ast.AST, bool]] = [(stmt, True) for stmt in reversed(source.tree.body)]
        while stack:
            node, is_runtime = stack.pop()
            if isinstance(node, ast.Import):
                for alias in node.names:
                    found = self._find(source, alias.name)
                    if found:
                        targets.add(found)
                        if is_runtime:
                            runtime_targets.add(found)
                    else:
                        unresolved(alias.name)
            elif isinstance(node, ast.ImportFrom):
                base = self._from_base(source, node)
                if base is None:
                    continue
                for alias in node.names:
                    found, _ = self._from_target(source, base, alias.name)
                    if found:
                        targets.add(found)
                        if is_runtime:
                            runtime_targets.add(found)
                    elif not node.level:
                        unresolved(base)
            elif isinstance(node, _FunctionNode):
                # Lazy imports inside functions do not execute at module import time.
                stack.extend((child, False) for child in reversed(node.body))
            elif isinstance(node, ast.If):
                tc = _is_type_checking(node.test)
                if tc is True:
                    stack.extend((child, is_runtime) for child in reversed(node.orelse))
                    stack.extend((child, False) for child in reversed(node.body))
                elif tc is False:
                    stack.extend((child, False) for child in reversed(node.orelse))
                    stack.extend((child, is_runtime) for child in reversed(node.body))
                else:
                    stack.extend((child, is_runtime) for child in reversed(node.orelse))
                    stack.extend((child, is_runtime) for child in reversed(node.body))
            else:
                # Imports in Python grammar only appear in statement blocks, never expressions.
                for block in _child_stmt_blocks(node):
                    stack.extend((child, is_runtime) for child in reversed(block))
        return targets, runtime_targets, external

    # -- symbol tables -----------------------------------------------------

    def _index(self, source: _Source) -> None:
        if source.tree is None:
            return
        source.scope = _Scope(module=source.name)
        self._bind(source, source.tree.body, source.scope, prefix="")
        source.exported = _literal_all(source.tree.body)
        for name, values in _assigned(source.tree, dicts_only=True).items():
            source.scope.bindings[name] = ("table", source.name, values[0][0])
        self._scan_frameworks(source)

    def _scan_frameworks(self, source: _Source) -> None:
        """Single statement-level scan for router factories, mounts, and Click/Typer decorators."""
        if source.tree is None:
            return
        stack: list[ast.AST] = list(reversed(source.tree.body))
        while stack:
            node = stack.pop()
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Call):
                factory = _dotted(node.value.func)
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if factory:
                    kind = factory[-1]
                    if kind in _ROUTER_FACTORIES:
                        prefix = _call_str_kwarg(node.value, ("prefix", "url_prefix"))
                        for target in targets:
                            if isinstance(target, ast.Name):
                                source.routers.add(target.id)
                                if prefix:
                                    self._own_router_prefixes[(source.name, target.id)] = prefix
                    elif kind in _CLI_FACTORIES:
                        for target in targets:
                            if isinstance(target, ast.Name):
                                source.click_groups.add(target.id)
            elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                call = node.value
                if isinstance(call.func, ast.Attribute) and call.func.attr in (
                    "include_router",
                    "register_blueprint",
                ):
                    source.mount_calls.append(call)
            elif isinstance(node, _FunctionNode):
                for dec in node.decorator_list:
                    expr = dec.func if isinstance(dec, ast.Call) else dec
                    names = _dotted(expr)
                    if names:
                        if names[-1] == "group":
                            source.click_groups.add(node.name)
                            source.has_click_decorators = True
                        elif names[-1] == "command":
                            source.has_click_decorators = True
                        elif names[-1] in _HTTP_VERBS | _MULTI_METHOD:
                            source.has_route_decorators = True
            for block in _child_stmt_blocks(node):
                stack.extend(reversed(block))

    def _find_changed_tables(self) -> None:
        """Find the dict literals whose entries are not all there is to them."""
        if not any(
            binding and binding[0] == "table"
            for source in self.sources.values()
            if source.scope
            for binding in source.scope.bindings.values()
        ):
            return
        for source in self.sources.values():
            if source.tree is None:
                continue
            nodes = list(ast.walk(source.tree))
            changed = {
                tuple(names)
                for node in nodes
                for expression in _changed(node)
                if (names := _dotted(expression))
            }
            # Functions can import a table too.
            imports = _Scope(parent=source.scope)
            if changed:
                self._bind(
                    source,
                    [node for node in nodes if isinstance(node, (ast.Import, ast.ImportFrom))],
                    imports,
                    prefix="",
                )
            for changed_names in changed:
                for scope in (source.scope, imports):
                    if scope is None:
                        continue
                    binding = self._resolve(scope, list(changed_names), set())
                    if binding and binding[0] == "table":
                        self.changed_tables.add(binding)

    def _bind(
        self, source: _Source, body: list, scope: _Scope, prefix: str, owner: str | None = None
    ) -> None:
        """Record the bindings made by ``body`` (not descending into nested scopes)."""
        handled = _handled_stores(body)
        for node in _walk(body):
            if isinstance(node, (*_FunctionNode, ast.ClassDef)):
                qualname = f"{prefix}{node.name}"
                if isinstance(node, ast.ClassDef):
                    source.classes[qualname] = node
                    scope.bindings[node.name] = ("class", source.name, qualname)
                    self._bind(source, node.body, _Scope(parent=scope), f"{qualname}.", qualname)
                else:
                    outer = scope.parent if owner and scope.parent is not None else scope
                    source.functions[qualname] = _Function(
                        source.name, qualname, node, outer, owner
                    )
                    scope.bindings[node.name] = ("def", source.name, qualname)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    bound = alias.asname or alias.name.partition(".")[0]
                    dotted = alias.name if alias.asname else bound
                    scope.bindings[bound] = ("module", source.name, dotted)
            elif isinstance(node, ast.ImportFrom):
                base = self._from_base(source, node)
                for alias in node.names:
                    if alias.name == "*":
                        if base is not None:
                            scope.stars.append(base)
                    else:
                        scope.bindings[alias.asname or alias.name] = (
                            None if base is None else ("import", source.name, base, alias.name)
                        )
            elif isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Call):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        # Rebinding to a different constructor makes the type unknown.
                        bound_val: tuple[str, ast.expr] | None = ("instance", node.value.func)
                        old = scope.bindings.get(target.id)
                        if target.id in scope.bindings and not (
                            old
                            and old[0] == "instance"
                            and bound_val is not None
                            and _dotted(old[1]) == _dotted(bound_val[1])
                        ):
                            bound_val = None
                        scope.bindings[target.id] = bound_val
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                if (node.id, node.lineno, node.col_offset) not in handled:
                    scope.bindings[node.id] = None

    def _function_scope(self, function: _Function) -> _Scope:
        key = (id(function.node), id(function.outer))
        cached = self._function_scopes.get(key)
        if cached is not None:
            return cached
        source = self.sources[function.module]
        scope = _Scope(parent=function.outer)
        arguments = function.node.args
        for arg in (
            *arguments.posonlyargs,
            *arguments.args,
            *arguments.kwonlyargs,
            arguments.vararg,
            arguments.kwarg,
        ):
            if arg is not None:
                scope.bindings[arg.arg] = None
        positional = [*arguments.posonlyargs, *arguments.args]
        if function.owner and positional and positional[0].arg in ("self", "cls"):
            scope.bindings[positional[0].arg] = ("self", function.module, function.owner)
        self._bind(source, function.node.body, scope, f"{function.qualname}.")
        for name, values in _assigned(function.node).items():
            functions = self._possible_functions(values, scope)
            if functions:
                scope.bindings[name] = ("functions", functions)
        self._function_scopes[key] = scope
        return scope

    def _cached_calls(self, function: _Function) -> list[tuple[ast.Call, list[_Step]]]:
        key = (id(function.node), id(function.outer))
        cached = self._function_calls.get(key)
        if cached is None:
            inner = self._function_scope(function)
            cached = list(self._calls(function.node.body, inner))
            self._function_calls[key] = cached
        return cached

    # -- call resolution ---------------------------------------------------

    def _symbol(self, module: str, names: list[str], seen: set) -> tuple | None:
        """Resolve ``names`` (e.g. ["Class", "method"]) inside an internal module."""
        source = self.sources[module]
        if not names:
            return ("module", module, module)
        if source.scope is None or (module, *names) in seen:
            return None
        seen.add((module, *names))
        if not self._exports(module, names[0]):
            submodule = _child(module, names[0])
            found = submodule in self.sources
            return self._symbol(submodule, names[1:], seen) if found else None
        if names[0] in source.scope.bindings:
            return self._resolve(source.scope, names, seen)
        star = self._star_source(module, names[0], set())
        return self._symbol(star, names, seen) if star is not None else None

    def _resolve(self, scope: _Scope, names: list[str], seen: set) -> tuple | None:
        """Resolve a dotted name to ("def"|"class"|"module", module, qualname).

        A module-level dict literal gives ("table", module, node).
        """
        binding, owner_scope = scope.lookup(names[0])
        rest = names[1:]
        if binding is None:
            if names[0] in owner_scope.bindings or owner_scope.module is None:
                return None
            star = self._star_source(owner_scope.module, names[0], set())
            return self._symbol(star, names, seen) if star else None
        kind = binding[0]
        if kind in ("def", "table"):
            return None if rest else binding
        if kind == "functions":
            return None
        if kind == "class":
            return self._member(binding, rest, seen) if rest else binding
        if kind == "self":
            return self._member(("class", *binding[1:]), rest, seen) if rest else None
        if kind == "instance":
            constructor = _dotted(binding[1])
            key = ("instance", id(binding[1]))
            if not rest or constructor is None or key in seen:
                return None
            seen.add(key)
            cls = self._resolve(owner_scope, constructor, seen)
            return self._member(cls, rest, seen) if cls and cls[0] == "class" else None
        importer = self.sources[binding[1]]
        if kind == "import":
            _, _, base, symbol = binding
            found, is_submodule = self._from_target(importer, base, symbol)
            if found is None:
                return None
            return self._symbol(found, rest if is_submodule else [symbol, *rest], seen)
        return self._module_path(importer, binding[2], rest, seen)

    def _module_path(
        self, importer: _Source, dotted: str, rest: list[str], seen: set
    ) -> tuple | None:
        """Resolve ``dotted.rest``, walking attributes from the outermost module.

        Going outside-in lets package bindings take precedence over submodules.
        """
        parts = [*dotted.split("."), *rest]
        for end in range(1, len(parts) + 1):
            found = self._find(importer, ".".join(parts[:end]))
            if found:
                return self._symbol(found, parts[end:], seen)
        return None

    def _member(self, cls: tuple, names: list[str], seen: set) -> tuple | None:
        """Look up ``names`` on a class, following internal base classes."""
        _, module, qualname = cls
        source = self.sources[module]
        if len(names) != 1 or ("member", module, qualname, names[0]) in seen:
            return None
        seen.add(("member", module, qualname, names[0]))
        method = f"{qualname}.{names[0]}"
        if method in source.functions:
            return ("def", module, method)
        if source.scope is None:
            return None
        for expression in source.classes[qualname].bases:
            base_names = _dotted(expression)
            base = base_names and self._resolve(source.scope, base_names, seen)
            if base and base[0] == "class":
                found = self._member(base, names, seen)
                if found:
                    return found
        return None

    def _looked_up(self, expression: ast.expr, scope: _Scope) -> list[tuple[ast.expr, _Scope]]:
        """The values, with their scopes, that ``table[key]`` or ``table.get(key)`` can give.

        The list is empty if ``expression`` is something else, or if the table is
        not known completely.
        """
        default = None
        if isinstance(expression, ast.Subscript):
            table, key = expression.value, expression.slice
        elif (
            isinstance(expression, ast.Call)
            and isinstance(expression.func, ast.Attribute)
            and expression.func.attr == "get"
            and not expression.keywords
            and len(expression.args) in (1, 2)
            and not any(isinstance(arg, ast.Starred) for arg in expression.args)
        ):
            table, key = expression.func.value, expression.args[0]
            default = expression.args[1] if len(expression.args) == 2 else None
        else:
            return []
        names = _dotted(table)
        binding = names and self._resolve(scope, names, set())
        if not binding or binding[0] != "table" or binding in self.changed_tables:
            return []
        _, module, node = binding
        if None in node.keys:  # ``**other``
            return []
        # As in Python, the last of several equal keys wins.
        entries = [(_key(k), value) for k, value in zip(node.keys, node.values, strict=False)]
        wanted = _key(key)
        if isinstance(wanted, ast.expr):
            values = list(dict(entries).values())
        else:
            values = []
            for k, value in entries:
                if isinstance(k, ast.expr):  # may be equal
                    values.append(value)
                elif k == wanted:
                    values = [value]  # replaces what an earlier key gave
                    default = None  # the key is present
        mod_scope = self.sources[module].scope
        found: list[tuple[ast.expr, _Scope]] = (
            [(value, mod_scope) for value in values] if mod_scope is not None else []
        )
        # None cannot be called, so it adds no possibility.
        if default is not None and not (
            isinstance(default, ast.Constant) and default.value is None
        ):
            found.append((default, scope))
        return found

    def _possible_functions(self, values: list[_Value], scope: _Scope) -> list[_Function]:
        """The functions that ``values`` can be, in order; none if anything else is possible."""
        found: dict[str, _Function] = {}
        for expression, position in values:
            for option, where in self._looked_up(expression, scope) or [(expression, scope)]:
                if position:
                    index, size = position
                    if (
                        not isinstance(option, ast.Tuple)
                        or len(option.elts) != size
                        or any(isinstance(e, ast.Starred) for e in option.elts)
                    ):
                        return []
                    option = option.elts[index]
                names = _dotted(option)
                target = names and self._resolve(where, names, set())
                if not target or target[0] != "def":
                    return []
                function = self.sources[target[1]].functions[target[2]]
                if function.owner and any(
                    (_dotted(d) or [""])[-1] in ("property", "cached_property")
                    for d in function.node.decorator_list
                ):
                    return []  # the value is what the property returns
                found.setdefault(function.ref, function)
        return list(found.values())

    def _callees(self, call: ast.Call, scope: _Scope) -> list[_Step]:
        """What an intra-repo call can run; several items are alternatives."""
        functions: list[_Function] = []
        if isinstance(call.func, ast.Name):
            binding, _ = scope.lookup(call.func.id)
            if binding and binding[0] == "functions":
                functions = binding[1]
        elif isinstance(call.func, (ast.Subscript, ast.Call)):  # table[key]()
            functions = self._possible_functions([(call.func, None)], scope)
        if functions:
            return [(function.ref, function) for function in functions]
        callee = self._callee(call, scope)
        return [callee] if callee else []

    def _callee(self, call: ast.Call, scope: _Scope) -> _Step | None:
        """Return (step, function to expand) for a call of a fixed intra-repo target."""
        names = _dotted(call.func)
        if names is not None:
            target = self._resolve(scope, names, set())
        elif isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Call):
            constructor = _dotted(call.func.value.func)  # Service().run()
            cls = self._resolve(scope, constructor, set()) if constructor else None
            target = (
                self._member(cls, [call.func.attr], set()) if cls and cls[0] == "class" else None
            )
        else:
            target = None
        if target is None or target[0] in ("module", "table"):
            return None
        kind, module, qualname = target
        if kind == "def":
            return f"{module}:{qualname}", self.sources[module].functions[qualname]
        init = self._member(target, ["__init__"], set())
        expand = self.sources[init[1]].functions[init[2]] if init else None
        return f"{module}:{qualname}", expand

    def _trace(
        self,
        entry: str,
        body: list,
        scope: _Scope,
        *,
        as_main: bool = False,
        start: int = 0,
        choice: tuple[ast.Call, int] | None = None,
    ) -> tuple[tuple[str, ...], dict[ast.Call, tuple[int, list[_Step]]]]:
        """Depth-first, source-ordered call trace starting at ``entry``.

        ``as_main`` says that ``body`` is module code run as ``__main__``. It
        does not carry into callees, which may live in imported modules.
        ``start`` is how many calls deep ``entry`` itself is.

        Calls with several possible functions add no steps, except that
        ``choice`` gives one such call and the index of the function to follow.
        The others are returned after the steps, in the order they were reached,
        with their smallest depth and their alternatives.
        """
        steps = {entry: None}  # insertion-ordered set
        open_calls: dict[ast.Call, tuple[int, list[_Step]]] = {}
        # A function is re-expanded only when reached by a shorter path, so
        # recursion terminates and the depth bound does not depend on call order.
        depths = {entry: start}
        stack = [(self._calls(body, scope, as_main=as_main), start)]
        while stack:
            calls, depth = stack[-1]
            item = next(calls, None)
            if item is None:
                stack.pop()
                continue
            if depth >= self.max_depth:
                continue
            call, callees = item
            if len(callees) == 1:
                step, function = callees[0]
            elif choice and call is choice[0]:
                step, function = callees[choice[1]]
            else:
                known = open_calls.get(call, (depth, callees))
                open_calls[call] = (min(depth, known[0]), known[1])
                continue
            steps.setdefault(step)
            if depth + 1 < depths.get(step, self.max_depth + 1):
                depths[step] = depth + 1
                if function is not None:
                    stack.append((iter(self._cached_calls(function)), depth + 1))
        return tuple(steps), open_calls

    def _calls(
        self, body: list, scope: _Scope, *, as_main: bool = False
    ) -> Iterator[tuple[ast.Call, list[_Step]]]:
        for node in _walk(body, evaluation_order=True, as_main=as_main):
            if isinstance(node, ast.Call):
                callees = self._callees(node, scope)
                if callees:
                    yield node, callees

    # -- flows -------------------------------------------------------------

    def _flows(
        self, flow: Flow, body: list, scope: _Scope, *, as_main: bool = False
    ) -> list[tuple[Flow, int, Flow]]:
        """Trace ``flow``, split into one flow per function that it can choose.

        Each comes after a sort key that keeps those flows together, in order.
        """
        steps, open_calls = self._trace(flow.entrypoint, body, scope, as_main=as_main)
        flow = replace(flow, steps=steps)
        if not open_calls:
            return [(flow, 0, flow)]

        def reach(call: ast.Call) -> int:
            depth, callees = open_calls[call]
            return len(
                {
                    step
                    for ref, function in callees
                    if function is not None
                    for step in self._trace(
                        ref, function.node.body, self._function_scope(function), start=depth + 1
                    )[0]
                }
            )

        call = max(open_calls, key=reach)  # the first one on a tie
        result = []
        for index, (_, function) in enumerate(open_calls[call][1]):
            if function is None:
                continue
            steps, _ = self._trace(
                flow.entrypoint, body, scope, as_main=as_main, choice=(call, index)
            )
            label = f"{flow.label}: {function.node.name}"
            result.append((flow, index, replace(flow, label=label, steps=steps)))
        return result

    def _find_router_prefixes(self) -> None:
        """Resolve ``include_router`` / ``register_blueprint`` mounts collected during indexing."""
        for name in sorted(self.sources):
            source = self.sources[name]
            if not source.mount_calls or source.scope is None:
                continue
            for node in source.mount_calls:
                if not isinstance(node.func, ast.Attribute):
                    continue
                method = node.func.attr
                prefix_kw = ("prefix",) if method == "include_router" else ("url_prefix",)
                mount_prefix = _call_str_kwarg(node, prefix_kw) or ""
                arg = node.args[0] if node.args else _call_kwarg(node, ("router", "blueprint"))
                target_ref = self._resolve_router_ref(source, arg) if arg is not None else None
                if target_ref is None:
                    continue
                parent_ref = self._resolve_router_ref(source, node.func.value)
                self._router_mounts.setdefault(target_ref, (parent_ref, mount_prefix))

    def _resolve_router_ref(self, source: _Source, expr: ast.expr) -> tuple[str, str] | None:
        """Resolve a router/blueprint/Click group expression to ``(module_name, var_name)``.

        Imports are followed to the module that defines the variable.
        """
        names = _dotted(expr)
        if not names or source.scope is None:
            return None
        module, name = source.name, names[-1]
        if len(names) > 1:
            target = self._resolve(source.scope, names[:-1], set())
            if not target or target[0] != "module":
                return None
            module = target[1]
        seen: set[tuple[str, str]] = set()
        while (module, name) not in seen:
            seen.add((module, name))
            scope = self.sources[module].scope
            binding = scope.bindings.get(name) if scope else None
            if not binding or binding[0] != "import":
                break
            found, is_submodule = self._from_target(self.sources[module], *binding[2:])
            if found is None or is_submodule:
                break
            module, name = found, binding[3]
        return module, name

    def _full_router_prefix(self, module: str, var_name: str) -> str:
        """Full URL prefix for ``(module, var_name)`` including parent mounts."""
        parts: list[str] = []
        current: tuple[str, str] | None = (module, var_name)
        seen: set[tuple[str, str]] = set()
        while current is not None and current not in seen:
            seen.add(current)
            own = self._own_router_prefixes.get(current, "")
            if own:
                parts.append(own)
            mounted = self._router_mounts.get(current)
            if mounted is None:
                break
            parent_ref, mount_prefix = mounted
            if mount_prefix:
                parts.append(mount_prefix)
            current = parent_ref
        return _join_url_paths(*reversed(parts))

    def _load_scripts(self) -> dict[tuple[str, str], list[str]]:
        """Map ``(module_name, qualname)`` to console/GUI script names from ``pyproject.toml``."""
        project = read_pyproject(self.root)
        found: dict[tuple[str, str], list[str]] = {}
        for section in ("scripts", "gui-scripts"):
            entries = project.get(section)
            if not isinstance(entries, dict):
                continue
            for script_name, target in sorted(entries.items()):
                if not isinstance(script_name, str) or not isinstance(target, str):
                    continue
                mod_name, sep, attr = target.strip().partition(":")
                if not sep or not attr:
                    continue
                if mod_name.strip() not in self.sources:
                    continue
                # A package often only imports the function from the module that has it.
                function = self._symbol(mod_name.strip(), attr.strip().split("."), set())
                if function and function[0] == "def":
                    found.setdefault((function[1], function[2]), []).append(script_name)
        return found

    def _click_command_name(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef, source: _Source
    ) -> str | None:
        """Command name if ``node`` has a Click/Typer command or group decorator."""
        for decorator in node.decorator_list:
            call = decorator if isinstance(decorator, ast.Call) else None
            expression = call.func if call else decorator
            names = _dotted(expression)
            if not names or names[-1] not in _CLI_DECORATORS:
                continue
            if isinstance(expression, ast.Attribute):
                known = names[-2] == "click" or self._is_click_group(source, expression.value)
            else:
                known = _imports_click(source)
            if not known:
                continue
            given = None
            if call:
                given = call.args[0] if call.args else _call_kwarg(call, ("name",))
            if isinstance(given, ast.Constant) and isinstance(given.value, str) and given.value:
                return given.value
            return node.name.lower().replace("_", "-")  # as Click and Typer do
        return None

    def _is_click_group(self, source: _Source, expression: ast.expr) -> bool:
        """Whether ``expression`` is a group of ``source``, or one that it imports."""
        names = _dotted(expression)
        if names and names[-1] in source.click_groups:
            return True
        found = self._resolve_router_ref(source, expression)
        return found is not None and found[1] in self.sources[found[0]].click_groups

    def _route_label(self, source: _Source, decorator: ast.expr) -> str | None:
        """Methods and path of a route, if ``decorator`` is one of a router's."""
        if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
            return None
        verb = decorator.func.attr
        receiver = _dotted(decorator.func.value)
        if verb not in _HTTP_VERBS | _MULTI_METHOD or not receiver:
            return None
        name = receiver[-1]
        router = self._resolve_router_ref(source, decorator.func.value)
        if not (
            name in _ROUTER_NAMES | source.routers
            or name.endswith(("_app", "_router", "_bp", "_blueprint"))
            or router is not None
            and router[1] in self.sources[router[0]].routers
        ):
            return None
        keywords = {k.arg: k.value for k in decorator.keywords}
        path = decorator.args[0] if decorator.args else keywords.get("path", keywords.get("rule"))
        if path is None:
            return None
        if isinstance(path, ast.Constant) and isinstance(path.value, str):
            text = path.value
        else:
            text = f"<{_code(path)}>"
        prefix = self._full_router_prefix(*router) if router else ""
        if prefix:
            text = _join_url_paths(prefix, text)
        if verb not in _MULTI_METHOD:
            return f"{verb.upper()} {text}"
        methods = keywords.get("methods")
        if methods is None:
            return f"GET {text}"
        listed = sorted(
            {
                e.value.upper()
                for e in getattr(methods, "elts", ())
                if isinstance(e, ast.Constant) and isinstance(e.value, str)
            }
        )
        return f"{','.join(listed) or 'ROUTE'} {text}"

    def _route_flows(self, source: _Source) -> list[tuple[Flow, int, Flow]]:
        if source.tree is None or not source.has_route_decorators:
            return []
        flows: list[tuple[Flow, int, Flow]] = []
        # Walk with each function's scope so handlers in app factories resolve.
        if source.scope is None:
            return []
        pending: list[tuple[list[ast.stmt], _Scope, str, str | None]] = [
            (source.tree.body, source.scope, "", None)
        ]
        while pending:
            body, scope, prefix, owner = pending.pop()
            for node in _walk(body):
                if isinstance(node, ast.ClassDef):
                    qualname = f"{prefix}{node.name}"
                    pending.append((node.body, scope, f"{qualname}.", qualname))
                elif isinstance(node, _FunctionNode):
                    function = _Function(source.name, f"{prefix}{node.name}", node, scope, owner)
                    inner = self._function_scope(function)
                    pending.append((node.body, inner, f"{function.qualname}.", None))
                    for decorator in node.decorator_list:
                        label = self._route_label(source, decorator)
                        if label:
                            flows.extend(
                                self._flows(
                                    Flow("http_route", label, source.name, function.ref),
                                    node.body,
                                    inner,
                                )
                            )
        return flows

    def _cli_flows(self, source: _Source) -> list[tuple[Flow, int, Flow]]:
        """CLI flows: pyproject scripts, Click/Typer commands, ``__main__``, ``main()``."""
        if source.tree is None:
            return []
        flows: list[tuple[Flow, int, Flow]] = []
        traced_refs: set[str] = set()

        # 1. pyproject.toml [project.scripts] / [project.gui-scripts]
        for (mod_name, qualname), script_names in sorted(self._scripts.items()):
            if mod_name != source.name:
                continue
            function = source.functions.get(qualname)
            if function is None:
                continue
            traced_refs.add(function.ref)
            inner = self._function_scope(function)
            flows.extend(
                self._flows(
                    Flow(
                        "cli_entrypoint",
                        f"{script_names[0]} ({source.name})",
                        source.name,
                        function.ref,
                    ),
                    function.node.body,
                    inner,
                )
            )

        # 2. Click / Typer decorated commands
        if source.has_click_decorators:
            for function in source.functions.values():
                if function.owner is not None or function.ref in traced_refs:
                    continue
                cmd_name = self._click_command_name(function.node, source)
                if cmd_name is None:
                    continue
                traced_refs.add(function.ref)
                inner = self._function_scope(function)
                flows.extend(
                    self._flows(
                        Flow(
                            "cli_entrypoint",
                            f"{cmd_name} ({source.name})",
                            source.name,
                            function.ref,
                        ),
                        function.node.body,
                        inner,
                    )
                )

        # 3. __main__.py or ``if __name__ == "__main__"`` guard, else fallback ``main()``
        is_dunder = source.path.rpartition("/")[2] == "__main__.py"
        guards = [
            n
            for n in _walk(source.tree.body, as_main=True)
            if isinstance(n, ast.If) and _is_main_guard(n)
        ]
        if (is_dunder or guards) and source.scope is not None:
            body = source.tree.body if is_dunder else [s for g in guards for s in g.body]
            entry = f"{source.name}:__main__"
            flows.extend(
                self._flows(
                    Flow("cli_entrypoint", f"__main__ ({source.name})", source.name, entry),
                    body,
                    source.scope,
                    as_main=True,
                )
            )
            return flows
        main = source.functions.get("main")
        if main is not None and main.ref not in traced_refs:
            inner = self._function_scope(main)
            flows.extend(
                self._flows(
                    Flow("cli_entrypoint", f"main() ({source.name})", source.name, main.ref),
                    main.node.body,
                    inner,
                )
            )
        return flows


def _walk(
    body: list, *, evaluation_order: bool = False, as_main: bool = False
) -> Iterator[ast.AST]:
    """Iterate the nodes of one scope in source order, iteratively.

    Function, class and lambda nodes are yielded (unless tracing calls) but not
    entered. With ``evaluation_order`` a node follows its children, so that the
    arguments of a call precede the call itself. With ``as_main`` branches that
    cannot execute when ``__name__ == "__main__"`` are left out.
    """
    stack: list[tuple[ast.AST, bool]] = [(node, False) for node in reversed(body)]
    while stack:
        node, expanded = stack.pop()
        if isinstance(node, _NestedScope):
            if not evaluation_order:
                yield node
            continue
        if expanded:
            yield node
            continue
        if evaluation_order:
            stack.append((node, True))
        else:
            yield node
        children = list(ast.iter_child_nodes(node))
        if as_main and isinstance(node, (ast.If, ast.IfExp)):
            truth = _truth_as_main(node.test)
            if truth is not None:
                taken = node.body if truth else node.orelse
                children = [node.test, *(taken if isinstance(taken, list) else [taken])]
        stack.extend((child, False) for child in reversed(children))


def _without_not(test: ast.expr) -> tuple[ast.expr, bool]:
    """``test`` without any ``not`` before it, and whether they negate it.

    Without recursion, as a file can have more of them in a row than Python can recurse.
    """
    negated = False
    while isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        test, negated = test.operand, not negated
    return test, negated


def _truth_as_main(test: ast.expr) -> bool | None:
    """Value of a condition on ``__name__`` in ``__main__``; None if unknown."""
    test, negated = _without_not(test)
    if negated:
        inner = _truth_as_main(test)
        return None if inner is None else not inner
    if isinstance(test, ast.BoolOp):
        values = [_truth_as_main(value) for value in test.values]
        decisive = isinstance(test.op, ast.Or)  # True decides "or", False "and"
        if decisive in values:
            return decisive
        return None if None in values else not decisive
    if not isinstance(test, ast.Compare) or len(test.ops) != 1:
        return None
    sides = [test.left, test.comparators[0]]
    if not (
        any(isinstance(s, ast.Name) and s.id == "__name__" for s in sides)
        and any(isinstance(s, ast.Constant) and s.value == "__main__" for s in sides)
    ):
        return None
    if isinstance(test.ops[0], ast.Eq):
        return True
    return False if isinstance(test.ops[0], ast.NotEq) else None


def _child(module: str, name: str) -> str:
    """Name of the submodule ``name`` of the package ``module``."""
    return name if module == "__init__" else f"{module}.{name}"


def _handled_stores(body: list) -> set[tuple[str, int, int]]:
    """Positions of stored names that must not become "unknown" bindings.

    Those are constructor assignments, which are bound separately, and bare
    annotations, which bind nothing.
    """
    found: set[tuple[str, int, int]] = set()
    for node in _walk(body):
        if (
            isinstance(node, (ast.Assign, ast.AnnAssign))
            and isinstance(node.value, ast.Call)
            or isinstance(node, ast.AnnAssign)
            and node.value is None
        ):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            found.update((t.id, t.lineno, t.col_offset) for t in targets if isinstance(t, ast.Name))
    return found


def _child_stmt_blocks(node: ast.AST) -> Iterator[list[ast.stmt]]:
    """Direct statement-list children of ``node`` (skipping expressions)."""
    for attr in ("body", "orelse", "finalbody"):
        block = getattr(node, attr, None)
        if isinstance(block, list) and block:
            yield block
    handlers = getattr(node, "handlers", None)
    if isinstance(handlers, list):
        for handler in handlers:
            if handler.body:
                yield handler.body
    cases = getattr(node, "cases", None)
    if isinstance(cases, list):
        for case in cases:
            if case.body:
                yield case.body


def _assigned(
    scope: ast.Module | ast.FunctionDef | ast.AsyncFunctionDef, *, dicts_only: bool = False
) -> dict[str, list[_Value]]:
    """The names that ``scope`` binds by plain or tuple assignment only.

    Each comes with its values in source order. Names that are bound in any
    other way, or that a nested scope can bind as well, are left out.
    """
    values: dict[str, list[_Value]] = {}
    simple: set[ast.expr] = set()  # targets of such assignments
    other: set[str] = set()
    for node in _walk(scope.body):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                named: list[tuple[ast.expr, tuple[int, int] | None]] = [(target, None)]
                if isinstance(target, (ast.Tuple, ast.List)) and not any(
                    isinstance(e, ast.Starred) for e in target.elts
                ):
                    named = [(e, (i, len(target.elts))) for i, e in enumerate(target.elts)]
                for name, position in named:
                    if isinstance(name, ast.Name):
                        simple.add(name)
                        if node.value is not None:  # else a bare annotation
                            values.setdefault(name.id, []).append((node.value, position))
        elif isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Store) and node not in simple:
                other.add(node.id)
        elif isinstance(node, ast.alias):
            other.add((node.asname or node.name).partition(".")[0])
        elif isinstance(
            node, (*_FunctionNode, ast.ClassDef, ast.ExceptHandler, ast.MatchAs, ast.MatchStar)
        ):
            if node.name is not None:
                other.add(node.name)
        elif isinstance(node, ast.MatchMapping):
            if node.rest is not None:
                other.add(node.rest)
    if dicts_only:
        values = {
            name: found
            for name, found in values.items()
            if name not in other
            and len(found) == 1
            and isinstance(found[0][0], ast.Dict)
            and found[0][1] is None
        }
    if values:
        for node in ast.walk(scope):
            if isinstance(node, (ast.Global, ast.Nonlocal)):
                other.update(node.names)
            elif isinstance(node, ast.NamedExpr):
                other.add(node.target.id)
        if not isinstance(scope, ast.Module):
            other.update(n.arg for n in ast.walk(scope.args) if isinstance(n, ast.arg))
    return {name: found for name, found in values.items() if name not in other}


def _changed(node: ast.AST) -> Iterator[ast.expr]:
    """The expressions whose value ``node`` may modify, or replace in its module.

    An assignment counts, as its target is another name to modify the value by.
    """
    if isinstance(node, (ast.Subscript, ast.Attribute)):
        if not isinstance(node.ctx, ast.Load):
            yield node.value if isinstance(node, ast.Subscript) else node
    elif isinstance(node, ast.Call):
        if isinstance(node.func, ast.Attribute) and node.func.attr in _DICT_CHANGES:
            yield node.func.value
    elif isinstance(node, ast.AugAssign):
        yield node.target
    elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and node.value:
        yield node.value


def _literal_all(body: list) -> frozenset[str] | None:
    """The names in ``__all__``, if it is assigned a literal list or tuple."""
    exported = None
    for node in _walk(body):
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, (ast.List, ast.Tuple))
            and any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets)
        ):
            exported = frozenset(
                e.value
                for e in node.value.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)
            )
    return exported


def _key(expression: ast.expr) -> object:
    """The value of a literal dict key; ``expression`` itself if it is not a literal."""
    try:
        value = ast.literal_eval(expression)
        hash(value)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return expression
    return value


def _dotted(expression: ast.expr) -> list[str] | None:
    names: list[str] = []
    while isinstance(expression, ast.Attribute):
        names.append(expression.attr)
        expression = expression.value
    if not isinstance(expression, ast.Name):
        return None
    names.append(expression.id)
    return names[::-1]


def _is_type_checking(test: ast.expr) -> bool | None:
    """Whether ``test`` is ``TYPE_CHECKING`` / ``typing.TYPE_CHECKING`` (or negated)."""
    test, negated = _without_not(test)
    names = _dotted(test)
    if names and names[-1] == "TYPE_CHECKING":
        return not negated
    return None


def _call_kwarg(call: ast.Call, names: tuple[str, ...]) -> ast.expr | None:
    for kw in call.keywords:
        if kw.arg in names:
            return kw.value
    return None


def _call_str_kwarg(call: ast.Call, names: tuple[str, ...]) -> str | None:
    expr = _call_kwarg(call, names)
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    return None


def _join_url_paths(*parts: str) -> str:
    """Join URL path segments cleanly without duplicate slashes."""
    cleaned = [p for p in parts if p]
    if not cleaned:
        return ""
    result = cleaned[0]
    for part in cleaned[1:]:
        if part.startswith("<"):
            result = f"{result.rstrip('/')}/{part}"
        elif part == "/":
            result = result if result.endswith("/") else f"{result}/"
        else:
            result = f"{result.rstrip('/')}/{part.lstrip('/')}"
    return result


def _imports_click(source: _Source) -> bool:
    return source.scope is not None and any(
        binding
        and binding[0] in ("module", "import")
        and binding[2].partition(".")[0] in ("click", "typer")
        for binding in source.scope.bindings.values()
    )


def _code(expression: ast.expr) -> str:
    try:
        return ast.unparse(expression)
    except RecursionError:  # such as a sum of thousands of parts
        return "…"


def _is_main_guard(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.If)
        and isinstance(node.test, ast.Compare)
        and _truth_as_main(node.test) is True
    )


def _doc(tree: ast.Module | None) -> str:
    """The first non-empty line of a module's docstring, cleaned and shortened."""
    docstring = ast.get_docstring(tree) if tree else None
    for line in (docstring or "").splitlines():
        # Escapes in the docstring can stand for anything, even lone surrogates.
        printable = "".join(char if char.isprintable() else " " for char in line)
        text = " ".join(printable.split())
        if text:
            return text[:_DOC_CHARS].rstrip()
    return ""


def _layer(source: _Source, *, has_routes: bool, has_cli: bool = False) -> str:
    """Classify by content first, then by the most specific matching name part."""
    parts = source.name.split(".")
    if any(p in ("test", "tests") or p.startswith("test_") for p in parts):
        return "other"
    if has_routes:
        return "controller"
    body = source.tree.body if source.tree else []
    if (
        has_cli
        or parts[-1] == "__main__"
        or parts[-1] in _ENTRY_STEMS
        and not source.is_package
        or any(_is_main_guard(n) for n in body)
    ):
        return "entrypoint"
    for part in reversed(parts):
        word = part.rpartition("_")[2]
        for layer, words in _LAYER_WORDS.items():
            if word in words:
                return layer
    return "other"


def _cycles(nodes: dict, edges: set[tuple[str, str]]) -> tuple[tuple[str, ...], ...]:
    """Strongly connected components with 2+ modules (iterative Kosaraju)."""
    forward: dict[str, list[str]] = {n: [] for n in nodes}
    backward: dict[str, list[str]] = {n: [] for n in nodes}
    for source, target in sorted(edges):
        forward[source].append(target)
        backward[target].append(source)

    order: list[str] = []
    seen: set[str] = set()
    for start in sorted(nodes):
        stack = [(start, False)]
        while stack:
            node, done = stack.pop()
            if done:
                order.append(node)
            elif node not in seen:
                seen.add(node)
                stack.append((node, True))
                stack.extend((n, False) for n in forward[node])

    assigned: set[str] = set()
    components: list[tuple[str, ...]] = []
    for start in reversed(order):
        if start in assigned:
            continue
        component, stack_ = [], [start]
        assigned.add(start)
        while stack_:
            node = stack_.pop()
            component.append(node)
            for previous in backward[node]:
                if previous not in assigned:
                    assigned.add(previous)
                    stack_.append(previous)
        if len(component) > 1:
            components.append(tuple(sorted(component)))
    return tuple(sorted(components))
