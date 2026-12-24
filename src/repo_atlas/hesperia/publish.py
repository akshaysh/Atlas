"""Publishers: where the finished artifacts of an agent run go.

A hosted wrapper can bring its own, which gets the same names and contents.
"""
from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path, PureWindowsPath
from typing import Protocol


class ArtifactPublisher(Protocol):
    def publish(self, artifacts: dict[str, str | bytes]) -> dict:
        """Publish files by name and return JSON-like facts about where they are."""
        ...


def encode_artifact(content: str | bytes) -> bytes:
    """The bytes of an artifact as they are published."""
    if isinstance(content, bytes):
        return content
    # Source files can name lone surrogates, which UTF-8 cannot encode.
    return content.encode("utf-8", errors="backslashreplace")


class InMemoryPublisher:
    """Hands the artifacts back, for a caller that delivers them itself."""

    def publish(self, artifacts: dict[str, str | bytes]) -> dict:
        return {"kind": "memory", "files": sorted(artifacts), "artifacts": dict(artifacts)}


class LocalDirPublisher:
    """Writes the artifacts into a directory, replacing files of the same names."""

    def __init__(self, out_dir: Path) -> None:
        self.out_dir = Path(out_dir)

    def publish(self, artifacts: dict[str, str | bytes]) -> dict:
        """Raises ``ValueError``, before anything is written, for a name that leads outside."""
        paths = self._paths(artifacts)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        for name, path in paths.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(encode_artifact(artifacts[name]))
        return {"kind": "local_dir", "out_dir": str(self.out_dir), "files": sorted(artifacts)}

    def _paths(self, names: Iterable[str]) -> dict[str, Path]:
        root = self.out_dir.resolve()
        paths = {}
        for name in names:
            asked = PureWindowsPath(name)  # knows the separators and roots of every system
            # On Windows, a colon also names a stream of a file.
            if not asked.parts or asked.anchor or ".." in asked.parts or ":" in name:
                raise ValueError(f"unsafe artifact name: {name!r}")
            path = root.joinpath(*asked.parts).resolve()
            if not path.is_relative_to(root):
                raise ValueError(f"artifact {name!r} goes through a link out of the directory")
            paths[name] = path
        return paths
