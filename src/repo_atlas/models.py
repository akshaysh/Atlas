"""Data model for the static repository graph."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import PurePosixPath


@dataclass(frozen=True, order=True)
class Module:
    name: str
    path: str  # POSIX path relative to the repository root
    package: str  # top-level package, "" for a standalone top-level module
    layer: str  # entrypoint | controller | service | model | storage | other
    external_imports: tuple[str, ...] = ()
    lines: int = 0  # number of lines of the file
    doc: str = ""  # first line of the docstring, shortened; "" if there is none


@dataclass(frozen=True, order=True)
class Dependency:
    source: str
    target: str


@dataclass(frozen=True, order=True)
class Flow:
    kind: str  # http_route | cli_entrypoint
    label: str
    module: str
    entrypoint: str  # "module:qualname"
    steps: tuple[str, ...] = ()


@dataclass(frozen=True, order=True)
class ParseError:
    path: str
    error: str


@dataclass(frozen=True)
class RepoGraph:
    repo_root: str  # where it is on this machine, as a POSIX path
    modules: tuple[Module, ...] = ()
    dependencies: tuple[Dependency, ...] = ()
    cycles: tuple[tuple[str, ...], ...] = ()
    flows: tuple[Flow, ...] = ()
    parse_errors: tuple[ParseError, ...] = ()

    def to_dict(self) -> dict:
        """Return a fresh, JSON-serializable dict (tuples become lists).

        Of ``repo_root`` it has only the name of the folder: the dict is made to be shared,
        and must not tell where on whose machine the repository is.
        """
        return {
            "repo_root": PurePosixPath(self.repo_root).name or ".",
            "modules": [
                {**asdict(m), "external_imports": list(m.external_imports)}
                for m in self.modules
            ],
            "dependencies": [asdict(d) for d in self.dependencies],
            "cycles": [list(c) for c in self.cycles],
            "flows": [{**asdict(f), "steps": list(f.steps)} for f in self.flows],
            "parse_errors": [asdict(e) for e in self.parse_errors],
        }
