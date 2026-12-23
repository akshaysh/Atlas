"""Static analysis of a Python repository using only the stdlib ``ast`` module.

Target code is parsed, never imported or executed. Resolution is conservative:
anything that cannot be determined statically is left out rather than guessed.
"""
from __future__ import annotations

import ast
import os
import sys
import warnings
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from repo_atlas.models import Dependency, Flow, Module, ParseError, RepoGraph

_SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", ".rw2-clones"}

_HTTP_VERBS = {"get", "post", "put", "delete", "patch"}
_ROUTER_NAMES = {"app", "router", "bp", "blueprint"}
_ROUTER_FACTORIES = {"FastAPI", "APIRouter", "Flask", "Blueprint"}

_ENTRY_STEMS = {"main", "cli", "app", "manage", "wsgi", "asgi"}
_LAYER_WORDS = {
    "controller": {
        "controller", "controllers", "route", "routes", "router", "routers",
        "api", "view", "views", "handler", "handlers", "endpoints",
    },
    "service": {"service", "services", "usecase", "usecases"},
    "model": {"model", "models", "schema", "schemas", "entity", "entities"},
    "storage": {
        "storage", "store", "stores", "repository", "repositories", "db",
        "database", "dao", "persistence",
    },
}

_FunctionNode = (ast.FunctionDef, ast.AsyncFunctionDef)
_NestedScope = (*_FunctionNode, ast.ClassDef, ast.Lambda)


@dataclass
class _Source:
    name: str
    path: str
    is_package: bool
    base: str  # dotted prefix of the directory a script here would import from
    tree: ast.Module | None = None
    scope: _Scope | None = None
    functions: dict[str, _Function] = field(default_factory=dict)
    classes: dict[str, ast.ClassDef] = field(default_factory=dict)


@dataclass
class _Scope:
    """Name bindings. A binding of ``None`` means "bound to something unknown"."""

    bindings: dict[str, tuple | None] = field(default_factory=dict)
    parent: _Scope | None = None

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


def analyze_repo(repo_root: Path, *, max_depth: int = 4) -> RepoGraph:
    """Analyze the Python sources below ``repo_root``.

    ``max_depth`` bounds how many calls deep each execution flow is traced from
    its entrypoint. Cycles are reported as strongly connected components (the
    sorted names of all mutually dependent modules).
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

    def run(self) -> RepoGraph:
        self._discover()
        for name in sorted(self.sources):
            source = self.sources[name]
            if source.tree is not None:
                self._index(source)

        modules: list[Module] = []
        edges: set[tuple[str, str]] = set()
        flows: list[Flow] = []
        for name in sorted(self.sources):
            source = self.sources[name]
            targets, external = self._imports(source)
            edges.update((name, target) for target in targets if target != name)
            routes = self._route_flows(source)
            cli = self._cli_flow(source)
            flows.extend(routes)
            if cli:
                flows.append(cli)
            modules.append(Module(
                name=name,
                path=source.path,
                package=self._package(source),
                layer=_layer(source, has_routes=bool(routes)),
                external_imports=tuple(sorted(external)),
            ))

        return RepoGraph(
            repo_root=self.root.as_posix(),
            modules=tuple(modules),
            dependencies=tuple(Dependency(s, t) for s, t in sorted(edges)),
            cycles=_cycles(self.sources, edges),
            flows=tuple(sorted(flows)),
            parse_errors=tuple(sorted(self.errors)),
        )

    # -- discovery ---------------------------------------------------------

    def _discover(self) -> None:
        files: list[Path] = []
        for directory, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(
                d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")
            )
            for filename in filenames:
                path = Path(directory, filename)
                # Never follow a file symlink that leads out of the repository.
                if filename.endswith(".py") and path.resolve().is_relative_to(self.root):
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
            if part == "src" and not (self.root.joinpath(*directories[: index + 1]) / "__init__.py").is_file():
                start = index + 1
        name_dirs = list(directories[start:])
        parts = name_dirs if is_package else [*name_dirs, path.stem]
        name = ".".join(parts) or "__init__"
        if name in self.sources:
            name = relative.as_posix()  # shadowed file: keep it, under a unique name

        package_depth = 0
        parent = path.parent
        while package_depth < len(name_dirs) and (parent / "__init__.py").is_file():
            package_depth += 1
            parent = parent.parent
        base = ".".join(name_dirs[: len(name_dirs) - package_depth])

        source = _Source(name, relative.as_posix(), is_package, base)
        self.sources[name] = source
        try:
            data = path.read_bytes()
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

    def _package(self, source: _Source) -> str:
        top, dot, _ = source.name.partition(".")
        if source.path == source.name:  # shadowed file named by its path
            return ""
        return top if dot or source.is_package and source.name != "__init__" else ""

    # -- import resolution -------------------------------------------------

    def _find(self, importer: _Source, dotted: str) -> str | None:
        """Return the internal module that ``dotted`` names when seen from ``importer``."""
        if dotted in self.sources:
            return dotted
        if importer.base and dotted.partition(".")[0] not in sys.stdlib_module_names:
            local = f"{importer.base}.{dotted}"
            if local in self.sources:
                return local
        return None

    def _is_internal(self, importer: _Source, dotted: str) -> bool:
        top = dotted.partition(".")[0]
        if top in self.namespaces:
            return True
        return (
            bool(importer.base)
            and top not in sys.stdlib_module_names
            and f"{importer.base}.{top}" in self.namespaces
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

    def _imports(self, source: _Source) -> tuple[set[str], set[str]]:
        targets: set[str] = set()
        external: set[str] = set()

        def unresolved(dotted: str) -> None:
            if dotted and not self._is_internal(source, dotted):
                external.add(dotted.partition(".")[0])

        for node in ast.walk(source.tree) if source.tree else ():
            if isinstance(node, ast.Import):
                for alias in node.names:
                    found = self._find(source, alias.name)
                    if found:
                        targets.add(found)
                    else:
                        unresolved(alias.name)
            elif isinstance(node, ast.ImportFrom):
                base = self._from_base(source, node)
                if base is None:
                    continue
                for alias in node.names:
                    submodule = f"{base}.{alias.name}" if base else alias.name
                    found = (alias.name != "*" and self._find(source, submodule)) or (
                        self._find(source, base or "__init__")
                    )
                    if found:
                        targets.add(found)
                    elif not node.level:
                        unresolved(base)
        return targets, external

    # -- symbol tables -----------------------------------------------------

    def _index(self, source: _Source) -> None:
        source.scope = _Scope()
        self._bind(source, source.tree.body, source.scope, prefix="")

    def _bind(self, source: _Source, body: list, scope: _Scope, prefix: str,
              owner: str | None = None) -> None:
        """Record the bindings made by ``body`` (not descending into nested scopes)."""
        constructed = _constructed(body)
        for node in _walk(body):
            if isinstance(node, (*_FunctionNode, ast.ClassDef)):
                qualname = f"{prefix}{node.name}"
                if isinstance(node, ast.ClassDef):
                    source.classes[qualname] = node
                    scope.bindings[node.name] = ("class", source.name, qualname)
                    self._bind(source, node.body, _Scope(parent=scope), f"{qualname}.", qualname)
                else:
                    outer = scope.parent if owner else scope  # methods skip class scope
                    source.functions[qualname] = _Function(
                        source.name, qualname, node, outer, owner)
                    scope.bindings[node.name] = ("def", source.name, qualname)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    bound = alias.asname or alias.name.partition(".")[0]
                    dotted = alias.name if alias.asname else bound
                    scope.bindings[bound] = ("module", source.name, dotted)
            elif isinstance(node, ast.ImportFrom):
                base = self._from_base(source, node)
                for alias in node.names:
                    if alias.name != "*":
                        scope.bindings[alias.asname or alias.name] = (
                            None if base is None
                            else ("import", source.name, base, alias.name))
            elif isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Call):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        # Rebinding to a different constructor makes the type unknown.
                        value = ("instance", node.value.func)
                        old = scope.bindings.get(target.id)
                        if target.id in scope.bindings and not (
                                old and old[0] == "instance"
                                and ast.dump(old[1]) == ast.dump(value[1])):
                            value = None
                        scope.bindings[target.id] = value
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                # Names stored by a constructor assignment are handled above.
                if (node.id, node.lineno, node.col_offset) not in constructed:
                    scope.bindings[node.id] = None

    def _function_scope(self, function: _Function) -> _Scope:
        source = self.sources[function.module]
        scope = _Scope(parent=function.outer)
        arguments = function.node.args
        for arg in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs,
                    arguments.vararg, arguments.kwarg):
            if arg is not None:
                scope.bindings[arg.arg] = None
        positional = [*arguments.posonlyargs, *arguments.args]
        if function.owner and positional and positional[0].arg in ("self", "cls"):
            scope.bindings[positional[0].arg] = ("self", function.module, function.owner)
        self._bind(source, function.node.body, scope, f"{function.qualname}.")
        return scope

    # -- call resolution ---------------------------------------------------

    def _symbol(self, module: str, names: list[str], seen: set) -> tuple | None:
        """Resolve ``names`` (e.g. ["Class", "method"]) inside an internal module."""
        source = self.sources[module]
        if not names:
            return ("module", module, module)
        if source.scope is None or (module, *names) in seen:
            return None
        seen.add((module, *names))
        if names[0] in source.scope.bindings:
            return self._resolve(source.scope, names, seen)
        submodule = f"{module}.{names[0]}"
        return self._symbol(submodule, names[1:], seen) if submodule in self.sources else None

    def _resolve(self, scope: _Scope, names: list[str], seen: set) -> tuple | None:
        """Resolve a dotted name to ("def"|"class"|"module", module, qualname)."""
        binding, owner_scope = scope.lookup(names[0])
        rest = names[1:]
        if binding is None:
            return None
        kind = binding[0]
        if kind == "def":
            return None if rest else binding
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
            submodule = self._find(importer, f"{base}.{symbol}" if base else symbol)
            if submodule:
                return self._module_path(importer, submodule, rest, seen)
            found = self._find(importer, base or "__init__")
            return self._symbol(found, [symbol, *rest], seen) if found else None
        return self._module_path(importer, binding[2], rest, seen)

    def _module_path(self, importer: _Source, dotted: str, rest: list[str],
                     seen: set) -> tuple | None:
        """Resolve ``dotted.rest``, using the longest prefix that is a module."""
        parts = [*dotted.split("."), *rest]
        for end in range(len(parts), 0, -1):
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
        for expression in source.classes[qualname].bases:
            base_names = _dotted(expression)
            base = base_names and self._resolve(source.scope, base_names, seen)
            if base and base[0] == "class":
                found = self._member(base, names, seen)
                if found:
                    return found
        return None

    def _callee(self, call: ast.Call, scope: _Scope) -> tuple[str, _Function | None] | None:
        """Return (step, function to expand) for an intra-repo call."""
        names = _dotted(call.func)
        if names is not None:
            target = self._resolve(scope, names, set())
        elif isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Call):
            constructor = _dotted(call.func.value.func)  # Service().run()
            cls = constructor and self._resolve(scope, constructor, set())
            is_class = cls and cls[0] == "class"
            target = self._member(cls, [call.func.attr], set()) if is_class else None
        else:
            target = None
        if target is None or target[0] == "module":
            return None
        kind, module, qualname = target
        if kind == "def":
            return f"{module}:{qualname}", self.sources[module].functions[qualname]
        init = self._member(target, ["__init__"], set())
        expand = self.sources[init[1]].functions[init[2]] if init else None
        return f"{module}:{qualname}", expand

    def _trace(self, entry: str, body: list, scope: _Scope) -> tuple[str, ...]:
        """Depth-first, source-ordered call trace starting at ``entry``."""
        steps = {entry: None}  # insertion-ordered set
        # A function is re-expanded only when reached by a shorter path, so
        # recursion terminates and the depth bound does not depend on call order.
        depths = {entry: 0}
        stack = [(self._calls(body, scope), 0)]
        while stack:
            calls, depth = stack[-1]
            item = next(calls, None)
            if item is None:
                stack.pop()
                continue
            step, function = item
            if depth >= self.max_depth:
                continue
            steps.setdefault(step)
            if depth + 1 < depths.get(step, self.max_depth + 1):
                depths[step] = depth + 1
                if function is not None:
                    inner = self._function_scope(function)
                    stack.append((self._calls(function.node.body, inner), depth + 1))
        return tuple(steps)

    def _calls(self, body: list, scope: _Scope) -> Iterator[tuple[str, _Function | None]]:
        for node in _walk(body, evaluation_order=True):
            if isinstance(node, ast.Call):
                callee = self._callee(node, scope)
                if callee:
                    yield callee

    # -- flows -------------------------------------------------------------

    def _route_flows(self, source: _Source) -> list[Flow]:
        if source.tree is None:
            return []
        routers = set(_ROUTER_NAMES)
        for node in ast.walk(source.tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                factory = _dotted(node.value.func)
                if factory and factory[-1] in _ROUTER_FACTORIES:
                    routers.update(t.id for t in node.targets if isinstance(t, ast.Name))

        flows: list[Flow] = []
        # Building function scopes is costly; skip modules without any routes.
        if not any(_route_label(d, routers)
                   for node in ast.walk(source.tree) if isinstance(node, _FunctionNode)
                   for d in node.decorator_list):
            return flows
        # Walk with each function's scope so handlers in app factories resolve.
        pending = [(source.tree.body, source.scope, "", None)]
        while pending:
            body, scope, prefix, owner = pending.pop()
            for node in _walk(body):
                if isinstance(node, ast.ClassDef):
                    qualname = f"{prefix}{node.name}"
                    pending.append((node.body, scope, f"{qualname}.", qualname))
                elif isinstance(node, _FunctionNode):
                    function = _Function(
                        source.name, f"{prefix}{node.name}", node, scope, owner)
                    inner = self._function_scope(function)
                    pending.append((node.body, inner, f"{function.qualname}.", None))
                    for decorator in node.decorator_list:
                        label = _route_label(decorator, routers)
                        if label:
                            flows.append(Flow(
                                "http_route", label, source.name, function.ref,
                                self._trace(function.ref, node.body, inner)))
        return flows

    def _cli_flow(self, source: _Source) -> Flow | None:
        """One CLI flow per module: ``__main__`` if runnable, else ``main()``."""
        if source.tree is None:
            return None
        is_dunder = source.path.rpartition("/")[2] == "__main__.py"
        guards = [n for n in _walk(source.tree.body) if _is_main_guard(n)]
        if is_dunder or guards:
            body = source.tree.body if is_dunder else [s for g in guards for s in g.body]
            entry = f"{source.name}:__main__"
            return Flow("cli_entrypoint", f"__main__ ({source.name})", source.name,
                        entry, self._trace(entry, body, source.scope))
        main = source.functions.get("main")
        if main is None:
            return None
        inner = self._function_scope(main)
        return Flow("cli_entrypoint", f"main() ({source.name})", source.name,
                    main.ref, self._trace(main.ref, main.node.body, inner))


def _walk(body: list, *, evaluation_order: bool = False) -> Iterator[ast.AST]:
    """Iterate the nodes of one scope in source order, iteratively.

    Function, class and lambda nodes are yielded (unless tracing calls) but not
    entered. With ``evaluation_order`` a node follows its children, so that the
    arguments of a call precede the call itself.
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
        stack.extend((child, False) for child in reversed(list(ast.iter_child_nodes(node))))


def _constructed(body: list) -> set[tuple[str, int, int]]:
    """Positions of names assigned directly from a call."""
    found: set[tuple[str, int, int]] = set()
    for node in _walk(body):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Call):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            found.update((t.id, t.lineno, t.col_offset)
                         for t in targets if isinstance(t, ast.Name))
    return found


def _dotted(expression: ast.expr) -> list[str] | None:
    names: list[str] = []
    while isinstance(expression, ast.Attribute):
        names.append(expression.attr)
        expression = expression.value
    if not isinstance(expression, ast.Name):
        return None
    names.append(expression.id)
    return names[::-1]


def _route_label(decorator: ast.expr, routers: set[str]) -> str | None:
    if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
        return None
    verb = decorator.func.attr
    receiver = _dotted(decorator.func.value)
    if verb not in _HTTP_VERBS and verb != "route" or not receiver:
        return None
    name = receiver[-1]
    if name not in routers and not name.endswith(("_app", "_router", "_bp", "_blueprint")):
        return None
    keywords = {k.arg: k.value for k in decorator.keywords}
    path = decorator.args[0] if decorator.args else keywords.get("path", keywords.get("rule"))
    if path is None:
        return None
    if isinstance(path, ast.Constant) and isinstance(path.value, str):
        text = path.value
    else:
        text = f"<{ast.unparse(path)}>"
    if verb != "route":
        return f"{verb.upper()} {text}"
    methods = keywords.get("methods")
    if methods is None:
        return f"GET {text}"
    listed = sorted({
        e.value.upper() for e in getattr(methods, "elts", ())
        if isinstance(e, ast.Constant) and isinstance(e.value, str)
    })
    return f"{','.join(listed) or 'ROUTE'} {text}"


def _is_main_guard(node: ast.AST) -> bool:
    if not isinstance(node, ast.If) or not isinstance(node.test, ast.Compare):
        return False
    test = node.test
    if len(test.ops) != 1 or not isinstance(test.ops[0], ast.Eq):
        return False
    sides = [test.left, test.comparators[0]]
    return (any(isinstance(s, ast.Name) and s.id == "__name__" for s in sides)
            and any(isinstance(s, ast.Constant) and s.value == "__main__" for s in sides))


def _layer(source: _Source, *, has_routes: bool) -> str:
    """Classify by content first, then by the most specific matching name part."""
    parts = source.name.split(".")
    if any(p in ("test", "tests") or p.startswith("test_") for p in parts):
        return "other"
    if has_routes:
        return "controller"
    body = source.tree.body if source.tree else []
    if (parts[-1] == "__main__" or parts[-1] in _ENTRY_STEMS and not source.is_package
            or any(_is_main_guard(n) for n in body)):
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
