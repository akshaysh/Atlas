"""Reading and writing local files, without following links to where they must not lead."""

from __future__ import annotations

import json
import os
import re
import stat
import tomllib
import uuid
from pathlib import Path

from repo_atlas.common.checks import as_object

# Windows device-namespace paths that are plain local paths, as os.readlink
# returns them. Every other path starting with two slashes may be remote.
_LOCAL_DEVICE = re.compile(r"\\\\\?\\(?:[A-Za-z]:|Volume\{[^\\]*\})\\")
_MAX_LINKS = 40
MAX_FILE_BYTES = 256 * 1024
# Windows sets this bit in the tag of everything that stands for another file.
_NAME_SURROGATE = 0x20000000


def reject_network(path: str) -> None:
    path = path.replace("/", "\\")
    if path.startswith("\\\\") and not _LOCAL_DEVICE.match(path):
        raise ValueError(f"network paths are not allowed: {path!r}")


def resolve_local(path: Path) -> Path:
    """Resolve ``path`` without ever touching a network (UNC) location.

    ``Path.resolve`` would contact the server while following a link to a
    share, so links are read one component at a time and checked first.
    """
    links = 0
    while True:
        path = path.absolute()
        reject_network(str(path))
        resolved, parts = Path(path.anchor), path.parts[1:]
        for index, part in enumerate(parts):
            if part == "..":
                resolved = resolved.parent
                continue
            try:
                target = os.readlink(resolved / part)
            except (OSError, ValueError):  # not a link, or missing
                resolved /= part
                continue
            links += 1
            if links > _MAX_LINKS:
                raise ValueError(f"too many links in {path}")
            reject_network(target)
            path = resolved.joinpath(target, *parts[index + 1 :])
            break
        else:
            return resolved


def is_link(path: Path) -> bool:
    """Whether ``path`` is a symbolic link, a junction or a hard link."""
    info = path.lstat()
    return (
        stat.S_ISLNK(info.st_mode)
        or bool(getattr(info, "st_reparse_tag", 0) & _NAME_SURROGATE)
        or stat.S_ISREG(info.st_mode)
        and info.st_nlink > 1
    )


def is_reparse_point(root: Path, filename: str) -> bool:
    """Whether Windows keeps a reparse point of any kind at ``filename``.

    ``lstat`` follows those that do not stand for another file, if a driver handles them.
    The entry in the folder always tells.
    """
    if not os.path.lexists(root / filename):
        return False
    try:
        with os.scandir(resolve_local(root)) as entries:
            return any(
                getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT
                for entry in entries
                if os.path.normcase(entry.name) == os.path.normcase(filename)
            )
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot read {filename}: {error}") from error


def read_repo_start(path: Path) -> bytes:
    """The start of a file of a repository, which is not trusted: no link is followed.

    It is one byte longer than ``MAX_FILE_BYTES`` if the file is larger than that.
    """
    if is_link(path):
        raise ValueError("it is a link")
    if not path.is_file():
        raise ValueError("it is not a file")
    with path.open("rb") as file:
        return file.read(MAX_FILE_BYTES + 1)


def read_repo_json(root: Path, filename: str) -> dict | None:
    """The JSON object in a file at the top of a repository, or None if there is no file.

    The repository is not trusted, so links and very large files are refused.
    """
    if not os.path.lexists(root / filename):
        return None
    try:
        # The root may be reached through a link, but not one to a network share.
        content = read_repo_start(resolve_local(root) / filename)
        if len(content) > MAX_FILE_BYTES:
            raise ValueError(f"it is larger than {MAX_FILE_BYTES} bytes")
        data = json.loads(content.decode("utf-8-sig"))
    except (OSError, ValueError, RecursionError) as error:
        raise ValueError(f"cannot read {filename}: {error}") from error
    return as_object(data, filename)


def read_json(path: str | Path, what: str) -> dict:
    """The JSON object in a local file that the user named."""
    if not str(path):
        raise ValueError(f"{what} path must not be empty")
    try:
        data = json.loads(resolve_local(Path(path)).read_bytes().decode("utf-8-sig"))
    except (OSError, ValueError, RecursionError) as error:
        raise ValueError(f"cannot read {what} {path}: {error}") from error
    return as_object(data, f"{what} {path}")


def write_json(path: Path, data: dict) -> None:
    """Write ``data`` so that a failure leaves any file at ``path`` as it was."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def read_pyproject(root: Path) -> dict:
    """The ``[project]`` table of ``pyproject.toml``, or ``{}`` if missing or unreadable."""
    try:
        content = read_repo_start(root / "pyproject.toml")
        if len(content) > MAX_FILE_BYTES:
            return {}
        project = tomllib.loads(content.decode("utf-8-sig")).get("project")
    except (OSError, ValueError, RecursionError):
        return {}
    return project if isinstance(project, dict) else {}
