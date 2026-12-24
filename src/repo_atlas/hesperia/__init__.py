"""Hesperia: what an agent may use to describe a repository.

``AgentConfig`` says which agent runs and within which bounds. ``AtlasToolset`` is all that
the agent can do: read-only, deterministic tools whose results have no secrets in them.
``run_atlas_agent`` has a backend write the blueprint of a repository, checks and renders it,
and hands the artifacts to a publisher. Only ``LocalCLIBackend`` calls a model, through the
command line of Claude or Codex. Nothing here prints, asks or exits.
"""

from __future__ import annotations

from repo_atlas.hesperia.backend import AgentAnswerError, AgentBackend, AgentRunError
from repo_atlas.hesperia.config import (
    BACKENDS,
    CONFIG_FILENAME,
    AgentConfig,
    load_agent_config,
)
from repo_atlas.hesperia.local_cli import LocalCLIBackend
from repo_atlas.hesperia.publish import (
    ArtifactPublisher,
    InMemoryPublisher,
    LocalDirPublisher,
)
from repo_atlas.hesperia.runner import AgentRunResult, run_atlas_agent
from repo_atlas.hesperia.tools import AtlasToolset, read_repo_file, redact_secrets

__all__ = [
    "BACKENDS",
    "CONFIG_FILENAME",
    "AgentAnswerError",
    "AgentBackend",
    "AgentConfig",
    "AgentRunError",
    "AgentRunResult",
    "ArtifactPublisher",
    "AtlasToolset",
    "InMemoryPublisher",
    "LocalCLIBackend",
    "LocalDirPublisher",
    "load_agent_config",
    "read_repo_file",
    "redact_secrets",
    "run_atlas_agent",
]
