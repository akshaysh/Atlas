"""Publishers: where the finished artifacts of an agent run go.

A hosted wrapper can bring its own, which gets the same names and contents.
"""
from __future__ import annotations

import os
import stat
import uuid
from collections.abc import Iterable
from pathlib import Path, PureWindowsPath
from typing import Protocol

from repo_atlas.system_map import _is_link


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
    """Writes the artifacts into a directory, replacing files of the same names.

    Neither ``out_dir`` nor anything in it that is written to may be a link; only the folders
    above it may. A file with hard links is refused too, as it also belongs somewhere else.
    """

    def __init__(self, out_dir: Path) -> None:
        self.out_dir = Path(out_dir)

    def publish(self, artifacts: dict[str, str | bytes]) -> dict:
        """Raises ``ValueError``, before anything is written, for a destination it refuses.

        All contents are on the disk before the first file is replaced, and each file is
        replaced at once, so a failure to write leaves the old files as they were.
        """
        paths = self.destinations(artifacts)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        temporary: dict[Path, Path] = {}
        try:
            for name, path in paths.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                written = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
                with written.open("xb") as file:
                    temporary[path] = written
                    file.write(encode_artifact(artifacts[name]))
            for path, written in temporary.items():
                os.replace(written, path)
        finally:
            for written in temporary.values():
                written.unlink(missing_ok=True)
        return {"kind": "local_dir", "out_dir": str(self.out_dir), "files": sorted(artifacts)}

    def destinations(self, names: Iterable[str]) -> dict[str, Path]:
        """The file that each artifact would be written to. Nothing is written.

        Raises ``ValueError`` for a name that leads outside, for a link, also in place of
        ``out_dir``, or a file with hard links, for anything else that is no regular file, and
        for two names of one file.
        """
        # Before it is resolved, which would follow the link.
        _check_replaceable(self.out_dir.absolute(), "output directory", is_file=False)
        root = self.out_dir.resolve()
        paths: dict[str, Path] = {}
        for name in names:
            asked = PureWindowsPath(name)  # knows the separators and roots of every system
            # On Windows, a colon also names a stream of a file.
            if not asked.parts or asked.anchor or ".." in asked.parts or ":" in name:
                raise ValueError(f"unsafe artifact name: {name!r}")
            path = root
            for index, part in enumerate(asked.parts, 1):
                path /= part
                _check_replaceable(path, f"artifact {name!r}",
                                   is_file=index == len(asked.parts))
            paths[name] = path
        if len({path_key(path) for path in paths.values()}) < len(paths):
            raise ValueError("two artifacts have names of the same file")
        return paths


def path_key(path: Path) -> tuple[str, ...]:
    """Equal for two paths that some system takes for the same: case and final dots differ."""
    return tuple(part.rstrip(" .").casefold() for part in path.parts)


def _check_replaceable(path: Path, what: str, *, is_file: bool) -> None:
    try:
        mode = path.lstat().st_mode
        linked = _is_link(path)
    except FileNotFoundError:
        return
    if linked:
        raise ValueError(f"refused {what}: {str(path)!r} is a link or has hard links")
    if not (stat.S_ISREG(mode) if is_file else stat.S_ISDIR(mode)):
        raise ValueError(f"refused {what}: {str(path)!r} is not a "
                         f"{'regular file' if is_file else 'directory'}")
