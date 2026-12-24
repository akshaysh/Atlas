"""Git for repositories that are not trusted.

A repository that somebody else made can have settings that name programs: filters, hooks, a
file system monitor, or a remote to get missing files from. Whatever is read here switches
these off, so that Git runs no program of the repository and does not use the network.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

# Set while a Git hook runs, these would lead Git to another repository or index.
_GIT_LOCATION = {"GIT_COMMON_DIR", "GIT_DIR", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_WORK_TREE"}
_SHOWN_DIGITS = 12
_TIMEOUT_SECONDS = 30.0


def find_git() -> str:
    """The full path of Git.

    Not left to Windows, which would look in the current directory, maybe that of the
    repository, before anywhere else.
    """
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if os.path.isabs(folder) and (found := shutil.which(os.path.join(folder, "git"))):
            return found
    raise FileNotFoundError("git is not in PATH")


def safe_environment(git: str, repo: Path) -> dict[str, str]:
    """The variables for a Git that runs no other program and does not use the network."""
    environment = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION}
    environment |= {
        "GIT_ALLOW_PROTOCOL": "",  # none
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_OPTIONAL_LOCKS": "0",  # leave the index as it is, which also has a hook
        "GIT_TERMINAL_PROMPT": "0",
    }
    listed = subprocess.run(
        [git, "config", "--null", "--name-only", "--get-regexp", r"^filter\."],
        cwd=repo,
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=_TIMEOUT_SECONDS,
        check=False,
    ).stdout.decode("utf-8", errors="surrogateescape")
    filters = {key.rpartition(".")[0] for key in listed.split("\0") if key}
    off = [("core.fsmonitor", "false"), ("core.hooksPath", "/dev/null")]
    off += [
        (f"{name}.{key}", value)
        for name in sorted(filters)
        for key, value in (("clean", ""), ("smudge", ""), ("process", ""), ("required", "false"))
    ]
    first = int(environment.get("GIT_CONFIG_COUNT") or 0)
    for index, (key, value) in enumerate(off, first):
        environment[f"GIT_CONFIG_KEY_{index}"] = key
        environment[f"GIT_CONFIG_VALUE_{index}"] = value
    environment["GIT_CONFIG_COUNT"] = str(first + len(off))
    return environment


def _has_repository(folder: Path) -> bool:
    """Whether Git would look into ``.git`` in ``folder``: a link to a folder, or one itself."""
    path = folder / ".git"
    return path.is_file() or os.path.lexists(path / "HEAD")


def read_commit(repo: Path) -> str:
    """The start of the commit that the folder ``repo`` is at, or "" if it is not known.

    " and local changes" follows if a tracked file in ``repo`` differs from the commit, or a
    Python file is not tracked. This never raises: without Git, without a repository or
    without a commit, there is just nothing to tell.
    """
    try:
        root = Path(repo).resolve()
        if not any(_has_repository(folder) for folder in (root, *root.parents)):
            return ""  # which is not worth starting Git for
        git = find_git()
        environment = safe_environment(git, root)

        def read(*arguments: str) -> str:
            return subprocess.run(
                [git, *arguments],
                cwd=root,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=_TIMEOUT_SECONDS,
                check=True,
            ).stdout.decode("utf-8", errors="replace")

        commit = read("rev-parse", "--verify", "HEAD").strip()
        if not re.fullmatch("[0-9a-f]{40,64}", commit):
            return ""
        entries = read(
            "status",
            "--porcelain=v1",
            "-z",
            "--no-renames",
            "--untracked-files=all",
            # Only which commit a submodule is at. Git would run in it with its own settings.
            "--ignore-submodules=dirty",
            "--",
            ".",
        ).split("\0")
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    # An untracked repository inside of this one is listed as a folder, without its files.
    changed = any(
        entry.endswith((".py", "/")) if entry.startswith("??") else entry for entry in entries
    )
    return commit[:_SHOWN_DIGITS] + (" and local changes" if changed else "")
