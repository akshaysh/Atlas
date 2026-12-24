"""The local backends: the command lines of Claude and Codex, as their owner is logged in.

The repository is untrusted, and so is what the model answers. The command line can only
read, does not load settings from the repository, and never gets a key that is billed by use.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from repo_atlas.common.checks import check_choice
from repo_atlas.common.files import resolve_local
from repo_atlas.hesperia.backend import (
    MAX_DETAIL,
    AgentRunError,
    blueprint_prompt,
    parse_blueprint,
)
from repo_atlas.hesperia.config import AgentConfig
from repo_atlas.hesperia.tools import _SENSITIVE_NAMES, AtlasToolset, redact_secrets
from repo_atlas.project.brief import AtlasBrief

# -- environment and command -----------------------------------------------

# Each of these makes a command line bill by use, or could, instead of using the subscription.
_METERED = frozenset(
    (
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "CLAUDE_API_KEY",
        "OPENAI_API_KEY",
        "CODEX_API_KEY",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_BEARER_TOKEN_BEDROCK",
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_VERTEX",
        "CLAUDE_CODE_USE_FOUNDRY",
    )
)
_PROGRAMS = {"claude-cli": "claude", "codex-cli": "codex"}
_PROFILE_VARIABLES = {"claude-cli": "CLAUDE_CONFIG_DIR", "codex-cli": "CODEX_HOME"}
# The prompt goes to stdin: it can be longer than a command line may be on Windows.
_ARGUMENTS = {
    "claude-cli": (
        "-p",
        "--output-format",
        "text",
        "--tools",
        "Read,Glob,Grep",
        # Settings and MCP servers of the repository could run commands.
        "--setting-sources",
        "user",
        "--strict-mcp-config",
        "--no-session-persistence",
        # A Read rule also holds for Grep and Glob, and for all that is in a folder of that
        # name. Claude Code accepts Grep(path) rules too, but does not apply them.
        "--disallowedTools",
        ",".join(f"Read(**/{name})" for name in _SENSITIVE_NAMES),
    ),
    "codex-cli": (
        "exec",
        "--sandbox",
        "read-only",
        "--skip-git-repo-check",
        "--ephemeral",
        "--color",
        "never",
        "-",
    ),
}
_END_SECONDS = 5


def _find_program(name: str) -> str | None:
    """The full path of a program in PATH.

    Not left to Windows, which would look in the current directory, maybe that of the
    repository, before anywhere else.
    """
    folders = os.environ.get("PATH", "").split(os.pathsep)
    return next(
        (
            found
            for folder in folders
            if os.path.isabs(folder) and (found := shutil.which(os.path.join(folder, name)))
        ),
        None,
    )


def _run_program(
    command: list[str], *, input: str, timeout: float, **options
) -> subprocess.CompletedProcess:
    """Like ``subprocess.run``, but a timeout also ends what the program has started.

    ``claude`` and ``codex`` can be scripts that start the real program. That would go on, and
    ``subprocess.run`` would wait for it, as it still has the pipes.
    """
    process = subprocess.Popen(
        command, stdin=subprocess.PIPE, start_new_session=os.name != "nt", **options
    )
    try:
        stdout, stderr = process.communicate(input, timeout=timeout)
    except BaseException:  # also if the user interrupts it
        _end_tree(process)
        try:
            process.communicate(timeout=_END_SECONDS)
        except (subprocess.TimeoutExpired, OSError, ValueError):
            # Something still has the pipes, which is no reason to wait. On Windows, threads
            # read them and close them at the end; to close them here would wait for that.
            if sys.platform != "win32":
                for pipe in (process.stdin, process.stdout, process.stderr):
                    if pipe is not None:
                        with contextlib.suppress(OSError, ValueError):
                            pipe.close()
        raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def _end_tree(process: subprocess.Popen) -> None:
    try:
        if sys.platform == "win32":
            system = os.environ.get("SystemRoot", r"C:\Windows")
            subprocess.run(
                [
                    os.path.join(system, "System32", "taskkill.exe"),
                    "/T",
                    "/F",
                    "/PID",
                    str(process.pid),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_END_SECONDS,
                check=False,
            )
        else:
            os.killpg(process.pid, signal.SIGKILL)  # it leads a group of its own
    except (OSError, subprocess.TimeoutExpired):
        pass
    if process.poll() is None:
        with contextlib.suppress(OSError):  # it may have ended since
            process.kill()


def _is_inside(path: Path, folder: Path) -> bool:
    r"""Whether ``path`` is ``folder`` or in it, however the two are spelled.

    Windows has several names for a place, such as a short one or one with a ``\\?\`` prefix.
    """
    return path.is_relative_to(folder) or any(
        place.exists() and place.samefile(folder) for place in (path, *path.parents)
    )


class LocalCLIBackend:
    """Runs ``claude`` or ``codex`` once per blueprint, in the folder of the repository.

    ``runner`` is called like ``subprocess.run``.
    """

    def __init__(
        self,
        provider: Literal["claude-cli", "codex-cli"],
        *,
        config: AgentConfig,
        runner=_run_program,
    ) -> None:
        check_choice("provider", provider, tuple(_PROGRAMS))
        self.provider = provider
        self._config = config
        self._runner = runner

    def generate_blueprint(
        self,
        context: dict,
        *,
        toolset: AtlasToolset,
        brief: AtlasBrief,
        previous_spec: dict | None = None,
        validation_feedback: dict | None = None,
        user_feedback: str | None = None,
    ) -> dict:
        prompt = blueprint_prompt(
            context,
            brief,
            self._config.max_file_reads,
            previous_spec,
            validation_feedback,
            user_feedback,
        )
        return parse_blueprint(_PROGRAMS[self.provider], self._run(prompt, toolset._root))

    def _run(self, prompt: str, root: Path) -> str:
        name = _PROGRAMS[self.provider]
        environment = self._environment(os.environ, root)
        program = _find_program(name)
        if program is None:
            raise AgentRunError(f"{name} is not in PATH: install it and log in")
        seconds = self._config.timeout_seconds
        try:
            done = self._runner(
                [program, *_ARGUMENTS[self.provider]],
                input=prompt,
                cwd=root,
                env=environment,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                encoding="utf-8",
                errors="replace",
                timeout=seconds,
            )
        except subprocess.TimeoutExpired:
            raise AgentRunError(f"{name} took longer than {seconds} seconds") from None
        except OSError as error:
            raise AgentRunError(f"cannot run {name}: {error}") from error
        if done.returncode:
            # Claude reports some errors, such as a missing login, on stdout.
            detail = redact_secrets((done.stderr or "").strip() or (done.stdout or "").strip())
            raise AgentRunError(
                f"{name} failed with exit status {done.returncode}: "
                f"{detail[-MAX_DETAIL:] or 'no message'}"
            )
        return done.stdout or ""

    def _environment(self, base: Mapping[str, str], root: Path) -> dict[str, str]:
        environment = {key: value for key, value in base.items() if key.upper() not in _METERED}
        if self._config.profile is not None:
            try:
                folder = resolve_local(Path(os.path.expanduser(self._config.profile)))
            except ValueError as error:
                raise AgentRunError(f"invalid profile: {error}") from error
            if _is_inside(folder, root):  # its settings can run commands
                raise AgentRunError("the profile must not be inside of the repository")
            environment[_PROFILE_VARIABLES[self.provider]] = str(folder)
        return environment
