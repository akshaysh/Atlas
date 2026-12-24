"""Hesperia: what an agent may use to describe a repository.

``AgentConfig`` says which agent runs and within which bounds. ``AtlasToolset`` is all that
the agent can do: read-only, deterministic tools whose results have no secrets in them.
Nothing here prints, asks or exits, and nothing here calls a model.
"""
from __future__ import annotations

from repo_atlas.hesperia.config import (
    BACKENDS,
    CONFIG_FILENAME,
    AgentConfig,
    load_agent_config,
)
from repo_atlas.hesperia.tools import AtlasToolset, read_repo_file, redact_secrets

__all__ = [
    "BACKENDS",
    "CONFIG_FILENAME",
    "AgentConfig",
    "AtlasToolset",
    "load_agent_config",
    "read_repo_file",
    "redact_secrets",
]
