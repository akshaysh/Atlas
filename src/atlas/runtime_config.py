"""The runtime config of the operator: which kind of backend may run, and what it may do.

It is kept outside of any repository, in a ``runtime.toml`` that Atlas shares with Compass, so
that a repository that is analyzed cannot change it::

    schema_version = "1.0"
    mode = "bedrock"                            # or "subscription"

    [bedrock]                                   # all optional
    aws_profile = "team-sso"
    region = "us-east-1"
    allowed_regions = ["us-east-1"]
    model_id = "us.anthropic.claude-sonnet-5-6"
    allowed_models = ["us.anthropic.claude-sonnet-5-6"]

    [permissions]                               # for all tools, all optional
    require_secret_redaction = true

    [permissions.tools.atlas]                   # for Atlas only, replaces the above
    max_file_reads = 8

What only Compass uses is accepted but not checked, except for secrets. Unknown keys elsewhere
are errors, because a misspelled permission would otherwise go unnoticed. Neither the file nor
the environment may hold a secret: AWS is accessed with a profile or a role, and the local
backends with the login of their command line.
"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any

from atlas.cartographer.config import _BOUNDS
from atlas.cartographer.tools import redact_secrets
from atlas.common.checks import as_text, check_positive
from atlas.common.files import MAX_FILE_BYTES, reject_network, resolve_local
from atlas.common.git import _has_repository

RUNTIME_SCHEMA_VERSION = "1.0"
RUNTIME_FILENAME = "runtime.toml"
CONFIG_DIR_ENV = "RUNEWRIGHT_CONFIG_DIR"
MODE_ENV = "RUNEWRIGHT_MODE"
SUPPORTED_MODES = ("subscription", "bedrock")
RESERVED_MODES = ("api",)

LOCAL_BACKENDS = ("claude-cli", "codex-cli")
BEDROCK_BACKEND = "bedrock-strands"
AGENTCORE_BACKEND = "agentcore"
_MODE_BACKENDS = {"subscription": LOCAL_BACKENDS, "bedrock": (BEDROCK_BACKEND, AGENTCORE_BACKEND)}

_TOOL = "atlas"
_COMPASS_KEYS = {"default_builder", "default_reviewer", "subscription", "subscription_profiles"}
_TOP_LEVEL_KEYS = _COMPASS_KEYS | {"schema_version", "mode", "bedrock", "catalog", "permissions"}
_CATALOG_KEYS = {"source", "allowed_namespaces", "required_baseline", "expected_bucket_owner"}
# Parts of the names of credentials, however they are spelled: api_key, openaiApiKey, ...
_CREDENTIAL_NAMES = ("apikey", "accesskey", "secret", "token", "password", "credential")
_REDACTION_KEY = "require_secret_redaction"  # the one setting whose name looks like one
_NO_SECRETS = "use the login of a command line, or an AWS profile or role"


class RuntimeConfigError(ValueError):
    """The runtime config cannot be used, or does not allow a setting."""


class RuntimeModeError(RuntimeConfigError):
    """The mode is not available, or does not allow a backend."""


class RuntimePermissionError(RuntimeConfigError):
    """The permissions do not allow a backend, or the agent at all."""


@dataclass(frozen=True)
class BedrockRuntimeSettings:
    """An empty list allows only the value that is set, and nothing if there is none."""

    provider: str = BEDROCK_BACKEND
    aws_profile: str | None = None
    region: str | None = None
    allowed_regions: tuple[str, ...] = ()
    model_id: str | None = None
    allowed_models: tuple[str, ...] = ()


@dataclass(frozen=True)
class ToolPermissions:
    allow_shell: bool = False
    allow_repo_write: bool = False
    allow_network: bool = False
    allow_evidence_tools: bool = True
    require_secret_redaction: bool = True
    max_file_reads: int = 12
    max_repair_rounds: int = 3
    timeout_seconds: int = 300


@dataclass(frozen=True)
class RuntimeConfig:
    """``source`` says where it is from; ``permissions`` are those for Atlas."""

    mode: str
    source: str
    bedrock: BedrockRuntimeSettings = BedrockRuntimeSettings()
    permissions: ToolPermissions = ToolPermissions()
    catalog_source: str | None = None


class LocalFileConfigAdapter:
    """Reads ``runtime.toml`` from the first of these places that is given.

    They are ``config_path``, ``config_dir``, ``RUNEWRIGHT_CONFIG_DIR`` and the user's config
    directory. ``env`` replaces the environment of the process.
    """

    def __init__(
        self,
        config_dir: str | Path | None = None,
        config_path: str | Path | None = None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._required = config_path is not None
        self.path: Path | None  # None if the user has no home directory
        if config_path is not None:
            self.path = Path(config_path)
        else:
            folder = (
                _default_dir(os.environ if env is None else env)
                if config_dir is None
                else Path(config_dir)
            )
            self.path = None if folder is None else folder / RUNTIME_FILENAME

    def load(self) -> RuntimeConfig | None:
        """The config, or None if there is no file, unless ``config_path`` named it.

        Raises:
            RuntimeModeError: The mode is reserved or unknown.
            RuntimeConfigError: The file is at an unsafe place, unreadable or invalid.
        """
        if self.path is None or not (self._required or os.path.lexists(self.path)):
            return None
        try:
            content = _read_outside_git(self.path)
            data = tomllib.loads(content.decode("utf-8-sig"))
            _refuse_secrets(data)
            if _has_secret(content.decode("utf-8-sig")):  # such as in a comment
                raise RuntimeConfigError(f"it contains a secret; {_NO_SECRETS}")
            return _parse(data, str(self.path))
        except RuntimeModeError as error:
            raise RuntimeModeError(f"invalid runtime config {self.path}: {error}") from error
        except (OSError, ValueError, RecursionError) as error:
            raise RuntimeConfigError(f"invalid runtime config {self.path}: {error}") from error


class EnvConfigAdapter:
    """Reads the config from ``RUNEWRIGHT_*`` variables; an empty one counts as not set."""

    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        self._env = os.environ if env is None else env

    def load(self) -> RuntimeConfig | None:
        """The config, or None if ``RUNEWRIGHT_MODE`` is not set.

        Raises:
            RuntimeModeError: The mode is reserved or unknown.
            RuntimeConfigError: Another variable is invalid, or holds a secret.
        """
        if not self._env.get(MODE_ENV):
            return None
        bedrock: dict[str, object] = {}
        for name, key in (
            ("RUNEWRIGHT_BEDROCK_MODEL", "model_id"),
            ("RUNEWRIGHT_BEDROCK_REGION", "region"),
            ("RUNEWRIGHT_AWS_PROFILE", "aws_profile"),
        ):
            if value := self._text(name):
                bedrock[key] = value
        for name, key in (
            ("RUNEWRIGHT_BEDROCK_ALLOWED_MODELS", "allowed_models"),
            ("RUNEWRIGHT_BEDROCK_ALLOWED_REGIONS", "allowed_regions"),
        ):
            if value := self._text(name):
                bedrock[key] = [item.strip() for item in value.split(",") if item.strip()]
        permissions: dict[str, object] = {}
        name = "RUNEWRIGHT_PERM_REQUIRE_SECRET_REDACTION"
        if value := self._text(name).lower():
            if value not in ("true", "1", "false", "0"):
                raise RuntimeConfigError(f"{name} must be true or false")
            permissions[_REDACTION_KEY] = value in ("true", "1")
        data = {
            "schema_version": RUNTIME_SCHEMA_VERSION,
            "mode": self._text(MODE_ENV),
            "bedrock": bedrock,
            "permissions": permissions,
        }
        try:
            return _parse(data, "environment")
        except RuntimeModeError as error:
            raise RuntimeModeError(f"invalid {MODE_ENV}: {error}") from error
        except ValueError as error:
            raise RuntimeConfigError(
                f"invalid runtime config in the environment: {error}"
            ) from error

    def _text(self, name: str) -> str:
        value = self._env.get(name, "").strip()
        if _has_secret(value):
            raise RuntimeConfigError(f"{name} contains a secret; {_NO_SECRETS}")
        return value


def load_runtime_config(
    *,
    config_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    require_config: bool = False,
) -> RuntimeConfig | None:
    """The config of ``config_path``, else of the environment, else of the default file.

    Only one of them is used; they are never merged. Without any, the result is None, or a
    ``RuntimeConfigError`` if ``require_config``. A ``config_path`` has to exist.
    """
    config = None
    if config_path is None:
        config = EnvConfigAdapter(env).load()
    if config is None:
        config = LocalFileConfigAdapter(config_path=config_path, env=env).load()
    if config is None and require_config:
        raise RuntimeConfigError(
            f"no runtime config found; create {RUNTIME_FILENAME} in the user's config directory "
            f"or {CONFIG_DIR_ENV}, or set {MODE_ENV}"
        )
    return config


def enforce_atlas_runtime(
    config: RuntimeConfig,
    *,
    backend: str,
    bedrock_model_id: str | None = None,
    aws_region: str | None = None,
) -> ToolPermissions:
    """The permissions for a run of the agent with ``backend``, if ``config`` allows it.

    ``bedrock_model_id`` and ``aws_region`` default to those of ``config``. For the backend
    ``agentcore``, ``aws_region`` is that of its runtime, which decides on the model itself.
    The permissions already have what ``[permissions.tools.atlas]`` replaces. Whatever they
    say, Atlas never lets an agent use a shell or write to the repository.

    Raises:
        RuntimeModeError: The mode is not available, or does not allow the backend.
        RuntimeConfigError: The model or the region is not allowed.
        RuntimePermissionError: The backend does not redact secrets, but has to, or the agent
            may not use the tools that it needs to inspect the repository.
    """
    _check_mode(config.mode)
    allowed = _MODE_BACKENDS[config.mode]
    if backend not in allowed:
        raise RuntimeModeError(
            f"mode {config.mode} does not allow the backend {backend!r}; "
            f"allowed: {', '.join(allowed)}"
        )
    settings = config.bedrock
    if config.mode == "bedrock":
        _check_allowed(
            "model", bedrock_model_id, default=settings.model_id, allowed=settings.allowed_models
        )
        _check_allowed(
            "region", aws_region, default=settings.region, allowed=settings.allowed_regions
        )
    permissions = replace(config.permissions, allow_shell=False, allow_repo_write=False)
    if not permissions.allow_evidence_tools:
        raise RuntimePermissionError(
            "the agent needs tools to inspect the repository, but allow_evidence_tools is false; "
            f"to use it, set it to true in [permissions.tools.{_TOOL}] of the runtime config"
        )
    if backend in LOCAL_BACKENDS and permissions.require_secret_redaction:
        raise RuntimePermissionError(
            f"the backend {backend} reads files without redacting secrets, but "
            f"{_REDACTION_KEY} is true; for a repository without secrets, set it to false "
            f"in [permissions.tools.{_TOOL}] of the runtime config"
        )
    return permissions


def is_in_git(path: Path) -> bool:
    """Whether ``path``, or what it leads to, is inside of a Git repository or worktree.

    Any ``.git`` counts, even one that Git would not use, such as an empty folder: this decides
    what is trusted. Only in the user's home directory and above it does one without a HEAD not
    count, as a repository that is switched off there would rule out the default place.
    Raises ``ValueError`` for a network path, which is not accessed.
    """
    # The path as it is spelled comes second, as resolving it refuses network paths.
    places = (resolve_local(path), path.absolute())
    homes: tuple[Path, ...]
    try:
        homes = (Path.home(), Path.home().resolve())
    except RuntimeError:  # as for some services
        homes = ()
    lenient = {folder for home in homes for folder in (home, *home.parents)}
    return any(
        _has_repository(folder) if folder in lenient else os.path.lexists(folder / ".git")
        for place in places
        for folder in (place, *place.parents)
    )


# -- Files -----------------------------------------------------------------


def _default_dir(env: Mapping[str, str]) -> Path | None:
    if folder := env.get(CONFIG_DIR_ENV):
        return Path(folder)
    if os.name == "nt" and (local := env.get("LOCALAPPDATA")):
        return Path(local) / "runewright"
    try:
        home = Path.home()
    except RuntimeError:  # as for some services
        return None
    return home / ("AppData/Local" if os.name == "nt" else ".config") / "runewright"


def _read_outside_git(path: Path) -> bytes:
    path = path.absolute()
    reject_network(str(path))
    for place in (*reversed(path.parents), path):  # from the top, so that no link is followed
        if place.is_symlink() or place.is_junction():
            raise RuntimeConfigError(f"{place} is a symbolic link or a junction")
    if is_in_git(path):
        raise RuntimeConfigError("it is inside of a Git repository; keep it outside of any")
    if not path.is_file():
        raise RuntimeConfigError("there is no such file")
    with path.open("rb") as file:
        content = file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise RuntimeConfigError(f"it is larger than {MAX_FILE_BYTES} bytes")
    return content


# -- Secrets ---------------------------------------------------------------


def _has_secret(text: str) -> bool:
    return redact_secrets(text) != text


def _strings(value: object) -> Iterator[tuple[str, bool]]:
    """Every text in a TOML value, and whether it is a key."""
    if isinstance(value, str):
        yield value, False
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key, True
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _refuse_secrets(data: dict[str, Any]) -> None:
    """Raise an error that does not repeat the secret."""
    for text, is_key in _strings(data):
        if _has_secret(text):
            raise RuntimeConfigError(f"it contains a secret; {_NO_SECRETS}")
        name = "".join(filter(str.isalnum, text.lower()))
        if is_key and text != _REDACTION_KEY and any(part in name for part in _CREDENTIAL_NAMES):
            raise RuntimeConfigError(f"it must not have the key {text!r}; {_NO_SECRETS}")


# -- Values ----------------------------------------------------------------


def _parse(data: dict[str, Any], source: str) -> RuntimeConfig:
    _check_keys(data, _TOP_LEVEL_KEYS, "the top level")
    version = data.get("schema_version")
    if version != RUNTIME_SCHEMA_VERSION:
        raise RuntimeConfigError(
            f"schema_version is {version!r}, but must be {RUNTIME_SCHEMA_VERSION!r}"
        )
    if "mode" not in data:
        raise RuntimeConfigError(f"it has no mode; valid: {', '.join(SUPPORTED_MODES)}")
    _check_mode(data["mode"])
    catalog = _table(data, "catalog")
    _check_keys(catalog, _CATALOG_KEYS, "[catalog]")
    return RuntimeConfig(
        mode=data["mode"],
        source=source,
        bedrock=_bedrock(_table(data, "bedrock")),
        permissions=_permissions(_table(data, "permissions")),
        catalog_source=as_text(catalog["source"], "source") if "source" in catalog else None,
    )


def _check_mode(mode: object) -> None:
    if mode in RESERVED_MODES:
        raise RuntimeModeError(f"mode {mode} is not enabled")
    if mode not in SUPPORTED_MODES:
        raise RuntimeModeError(f"unknown mode {mode!r}; valid: {', '.join(SUPPORTED_MODES)}")


def _bedrock(table: dict[str, Any]) -> BedrockRuntimeSettings:
    known = {field.name for field in fields(BedrockRuntimeSettings)}
    _check_keys(table, known | {"agentcore_runtime_arn"}, "[bedrock]")  # which is for Compass
    values: dict[str, Any] = {}
    for key in known & table.keys():
        value = table[key]
        if not key.startswith("allowed_"):
            values[key] = as_text(value, key)
        elif isinstance(value, list):
            values[key] = tuple(as_text(item, f"each item of {key}") for item in value)
        else:
            raise RuntimeConfigError(f"{key} must be a list")
    return BedrockRuntimeSettings(**values)


def _permissions(table: dict[str, Any]) -> ToolPermissions:
    """The permissions of all tools, with those for Atlas in their place."""
    tools = _table(table, "tools")
    general = {key: value for key, value in table.items() if key != "tools"}
    own = _table(tools, _TOOL)
    known = {field.name for field in fields(ToolPermissions)}
    for values, where in ((general, "[permissions]"), (own, f"[permissions.tools.{_TOOL}]")):
        _check_keys(values, known, where)
        for key, value in values.items():
            if key in _BOUNDS:
                check_positive(key, value)
            elif not isinstance(value, bool):
                raise RuntimeConfigError(f"{key} must be true or false")
    return ToolPermissions(**(general | own))


def _table(data: dict[str, Any], key: str) -> dict[str, Any]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise RuntimeConfigError(f"{key} must be a table")
    return value


def _check_keys(table: dict[str, Any], known: set[str], where: str) -> None:
    if unknown := sorted(table.keys() - known):
        raise RuntimeConfigError(f"{where} has unknown keys: {', '.join(map(repr, unknown))}")


def _check_allowed(
    what: str, value: str | None, *, default: str | None, allowed: tuple[str, ...]
) -> None:
    value = value or default
    allowed = allowed or ((default,) if default else ())
    if not allowed:
        raise RuntimeConfigError(f"mode bedrock needs a {what}, or a list of allowed {what}s")
    if value is None:
        raise RuntimeConfigError(f"no {what} is given; allowed: {', '.join(allowed)}")
    if value not in allowed:
        raise RuntimeConfigError(
            f"the {what} {value!r} is not allowed; allowed: {', '.join(allowed)}"
        )
