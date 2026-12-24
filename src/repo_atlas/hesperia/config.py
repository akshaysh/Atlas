"""The settings of the agent: which backend runs it, and within which bounds.

The local backends use the subscription that their command line is logged in to, and the
hosted one uses AWS IAM. No setting takes a key, so none can be billed or leaked.
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from repo_atlas.brief import _check_choice, _read_json
from repo_atlas.design import _resolve_local
from repo_atlas.hesperia.tools import _check_positive, redact_secrets
from repo_atlas.system_map import _load, _object, _text

BACKENDS = ("claude-cli", "codex-cli", "bedrock-strands")
CONFIG_FILENAME = ".atlas-agent.json"

_BOUNDS = ("max_repair_rounds", "max_file_reads", "timeout_seconds")
_ENVIRONMENT = {
    "ATLAS_BACKEND": "backend",
    "ATLAS_PROFILE": "profile",
    "ATLAS_BEDROCK_MODEL": "bedrock_model_id",
    "AWS_REGION": "aws_region",
    "AWS_PROFILE": "aws_profile",
}
# Names of static credentials, however they are spelled: api_key, openaiApiKey, ...
_CREDENTIAL_KEY = re.compile(r"apikey|accesskey|secret|token|password|credential")
_NO_KEYS = ("static keys are not accepted: log in to the command line of the backend, "
            "or use an AWS profile or role")


@dataclass(frozen=True)
class AgentConfig:
    """Raises ``ValueError`` if constructed with an invalid value."""
    backend: str = "claude-cli"
    profile: str | None = None
    bedrock_model_id: str = "us.anthropic.claude-sonnet-4-20250514-v1:0"
    aws_region: str | None = None
    aws_profile: str | None = None
    max_repair_rounds: int = 3
    max_file_reads: int = 12
    timeout_seconds: int = 300

    def __post_init__(self) -> None:
        # First, as the other messages quote the value.
        for key, value in asdict(self).items():
            if isinstance(value, str) and redact_secrets(value) != value:
                raise ValueError(f"{key} contains a secret; {_NO_KEYS}")
        _check_choice("backend", self.backend, BACKENDS)
        _text(self.bedrock_model_id, "bedrock_model_id")
        for key in ("profile", "aws_region", "aws_profile"):
            if getattr(self, key) is not None:
                _text(getattr(self, key), key)
        for key in _BOUNDS:
            _check_positive(key, getattr(self, key))

    @classmethod
    def from_dict(cls, data: dict) -> AgentConfig:
        """Build a config from parsed JSON; a missing key takes its default."""
        known = [field.name for field in fields(cls)]
        for key in _object(data, "agent config"):
            if key not in known and _CREDENTIAL_KEY.search(re.sub(r"[\W_]", "", str(key).lower())):
                raise ValueError(f"agent config must not have the key {key!r}; {_NO_KEYS}")
        return cls(**_object(data, "agent config", known))

    def to_dict(self) -> dict:
        """Return a fresh, JSON-serializable dict."""
        return asdict(self)


def load_agent_config(path: str | Path | None = None, *,
                      env: Mapping[str, str] | None = None) -> AgentConfig:
    """Load a config.

    Without ``path``, ``.atlas-agent.json`` in the current directory is used if present,
    else the defaults. Variables of ``env``, by default the environment of the process,
    override the file unless they are empty. Raises ``ValueError`` for a file that is
    missing or invalid, and for network (UNC) paths, which are rejected without being
    accessed.
    """
    if path is not None:
        source, data = str(path), _read_json(path, "agent config")
    else:
        source, data = CONFIG_FILENAME, _load(_resolve_local(Path()), CONFIG_FILENAME) or {}
    try:
        # On its own, so that an override does not hide a mistake in the file.
        config = AgentConfig.from_dict(data)
    except ValueError as error:
        raise ValueError(f"invalid agent config {source}: {error}") from error
    env = os.environ if env is None else env
    overrides = {key: env[name] for name, key in _ENVIRONMENT.items() if env.get(name)}
    try:
        return AgentConfig.from_dict(config.to_dict() | overrides)
    except ValueError as error:
        raise ValueError(f"invalid agent config in the environment: {error}") from error
