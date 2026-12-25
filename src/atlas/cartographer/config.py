"""The settings of the agent: which backend runs it, and within which bounds.

The local backends use the subscription that their command line is logged in to, and the
hosted ones use AWS IAM. No setting takes a key, so none can be billed or leaked.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from atlas.cartographer.tools import redact_secrets
from atlas.common.checks import as_object, as_text, check_choice, check_positive
from atlas.common.files import read_json, read_repo_json, resolve_local

BACKENDS = ("claude-cli", "codex-cli", "bedrock-strands", "agentcore")
CONFIG_FILENAME = ".atlas-agent.json"

_BOUNDS = ("max_repair_rounds", "max_file_reads", "timeout_seconds")
_ENVIRONMENT = {
    "ATLAS_BACKEND": "backend",
    "ATLAS_PROFILE": "profile",
    "ATLAS_BEDROCK_MODEL": "bedrock_model_id",
    "AWS_REGION": "aws_region",
    "AWS_PROFILE": "aws_profile",
    "ATLAS_AGENTCORE_RUNTIME_ARN": "agentcore_runtime_arn",
    "ATLAS_AGENTCORE_REGION": "agentcore_region",
    "ATLAS_AGENTCORE_ALLOWED_REGIONS": "agentcore_allowed_regions",
}
# Names of static credentials, however they are spelled: api_key, openaiApiKey, ...
_CREDENTIAL_KEY = re.compile(r"apikey|accesskey|secret|token|password|credential")
_NO_KEYS = (
    "static keys are not accepted: log in to the command line of the backend, "
    "or use an AWS profile or role"
)


@dataclass(frozen=True)
class AgentConfig:
    """Raises ``ValueError`` if constructed with an invalid value.

    ``agentcore_region`` defaults to ``aws_region``. ``agentcore_allowed_regions`` may also be
    given as a list, or as one text with commas, and is always kept as a tuple. The model of
    the backend ``agentcore`` is up to its runtime, not to ``bedrock_model_id``.
    """

    backend: str = "claude-cli"
    profile: str | None = None
    bedrock_model_id: str = "us.anthropic.claude-sonnet-5-6"
    aws_region: str | None = None
    aws_profile: str | None = None
    max_repair_rounds: int = 3
    max_file_reads: int = 12
    timeout_seconds: int = 300
    agentcore_runtime_arn: str | None = None
    agentcore_region: str | None = None
    agentcore_allowed_regions: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        regions = _as_items(self.agentcore_allowed_regions, "agentcore_allowed_regions")
        object.__setattr__(self, "agentcore_allowed_regions", regions)
        # First, as the other messages quote the value.
        for key, value in asdict(self).items():
            texts = value if isinstance(value, tuple) else (value,)
            if any(isinstance(text, str) and redact_secrets(text) != text for text in texts):
                raise ValueError(f"{key} contains a secret; {_NO_KEYS}")
        check_choice("backend", self.backend, BACKENDS)
        as_text(self.bedrock_model_id, "bedrock_model_id")
        for region in regions:
            as_text(region, "each item of agentcore_allowed_regions")
        for key in (
            "profile",
            "aws_region",
            "aws_profile",
            "agentcore_runtime_arn",
            "agentcore_region",
        ):
            if getattr(self, key) is not None:
                as_text(getattr(self, key), key)
        for key in _BOUNDS:
            check_positive(key, getattr(self, key))

    @classmethod
    def from_dict(cls, data: dict) -> AgentConfig:
        """Build a config from parsed JSON; a missing key takes its default."""
        known = [field.name for field in fields(cls)]
        for key in as_object(data, "agent config"):
            if key not in known and _CREDENTIAL_KEY.search(re.sub(r"[\W_]", "", str(key).lower())):
                raise ValueError(f"agent config must not have the key {key!r}; {_NO_KEYS}")
        return cls(**as_object(data, "agent config", known))

    def to_dict(self) -> dict:
        """Return a fresh, JSON-serializable dict."""
        return asdict(self)


def _as_items(value: object, key: str) -> tuple:
    if isinstance(value, str):  # as in the environment
        return tuple(item.strip() for item in value.split(",") if item.strip())
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{key} must be a list")
    return tuple(value)


def load_agent_config(
    path: str | Path | None = None, *, env: Mapping[str, str] | None = None
) -> AgentConfig:
    """Load a config.

    Without ``path``, ``.atlas-agent.json`` in the current directory is used if present,
    else the defaults. Variables of ``env``, by default the environment of the process,
    override the file unless they are empty. Raises ``ValueError`` for a file that is
    missing or invalid, and for network (UNC) paths, which are rejected without being
    accessed.
    """
    if path is not None:
        source, data = str(path), read_json(path, "agent config")
    else:
        source, data = CONFIG_FILENAME, read_repo_json(resolve_local(Path()), CONFIG_FILENAME) or {}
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
