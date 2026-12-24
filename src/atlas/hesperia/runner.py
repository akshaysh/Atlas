"""The run of the agent: from a repository to published artifacts without anyone's help.

A model only writes the blueprint. Everything else is deterministic: the facts it starts
from, the checks that its blueprint has to pass, and the rendering. Nothing is saved or
published unless all checks pass.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from atlas import dione
from atlas.analysis.models import RepoGraph
from atlas.blueprint.spec import _MAX_DETAILS, ARCH_FILENAME, load_arch_spec
from atlas.blueprint.validation import _with_new_names
from atlas.common.checks import json_copy
from atlas.common.files import resolve_local, write_json
from atlas.hesperia.backend import AgentAnswerError, AgentBackend, AgentRunError
from atlas.hesperia.config import AgentConfig, load_agent_config
from atlas.hesperia.local_cli import LocalCLIBackend
from atlas.hesperia.publish import (
    ArtifactPublisher,
    InMemoryPublisher,
    LocalDirPublisher,
    encode_artifact,
    path_key,
)
from atlas.hesperia.tools import AtlasToolset, _redacted, redact_secrets
from atlas.output.design import DesignProfile
from atlas.output.export import TARGET_SIZES, export_figures, older_charts
from atlas.output.reports import atlas_profile, render_reports
from atlas.project.brief import AtlasBrief, load_brief
from atlas.project.content import load_content, original_names
from atlas.project.session import (
    AtlasSession,
    create_session,
    load_session,
    refine_session,
    save_session,
)

# Not ARCH_FILENAME, so that publishing into a repository does not replace its own blueprint.
BLUEPRINT_ARTIFACT = "atlas-arch.json"
_REPORTS = ("graph.json", "report.md", "report.html", BLUEPRINT_ARTIFACT)
# As many as there can be: the blueprint, which is not written yet, decides on the details.
_FIGURES = tuple(
    f"{name}.{extension}"
    for extension in ("svg", "png")
    for name in (
        "architecture",
        "flowchart",
        *(f"flowchart-{number}" for number in range(2, 2 + _MAX_DETAILS)),
    )
)


@dataclass(frozen=True)
class AgentRunResult:
    session_id: str
    rev_id: str
    backend: str
    valid: bool  # the blueprint has no errors; warnings that remain are in the summary
    validation_rounds: int  # how often the backend was asked, also without a usable answer
    style_violations: int  # how many were found; a run with any fails, so this is 0
    artifacts: dict[str, str | bytes]
    publish_result: dict
    # "project", "brief", "warnings" of the blueprint, "omitted", which is the number of its
    # omissions, and "notices"
    summary: dict

    def to_dict(self) -> dict:
        """Return a fresh, JSON-serializable dict, with only the names of the artifacts."""
        return {
            "session_id": self.session_id,
            "rev_id": self.rev_id,
            "backend": self.backend,
            "valid": self.valid,
            "validation_rounds": self.validation_rounds,
            "style_violations": self.style_violations,
            "artifacts": sorted(self.artifacts),
            "publish_result": {
                key: value for key, value in self.publish_result.items() if key != "artifacts"
            },
            "summary": json_copy(self.summary, "summary"),
        }


def run_atlas_agent(
    repo_root: Path,
    *,
    brief: AtlasBrief | None = None,
    config: AgentConfig | None = None,
    backend: AgentBackend | None = None,
    publisher: ArtifactPublisher | None = None,
    session_path: Path | None = None,
    feedback: str | None = None,
    profile: DesignProfile | None = None,
    write_blueprint: bool = False,
) -> AgentRunResult:
    """Have ``backend`` write a blueprint, then check, render and publish the atlas.

    A refused blueprint goes back to the backend up to ``config.max_repair_rounds`` times.
    Warnings count too, but do not stop the run: if no later round does better, or the
    backend fails in one, the best blueprint without errors is used. Advice does not count.
    The blueprint has to list what it leaves out; the one that the run starts from need not.
    It always says that an agent wrote it.

    By default, the config is that of ``load_agent_config``, the backend the one that it
    names, and the artifacts stay in memory. The session at ``session_path`` is continued,
    or created if there is none, and only written if a path is given. The brief is
    ``brief``, else that of the session, else the repository's own. ``feedback`` is for the
    backend, which improves the last blueprint of the session if that is still next to its
    file, else the repository's. ``write_blueprint`` saves the new one in the repository.
    The session must not be at the place of another file that the run writes. Both are only
    written once the artifacts are published.

    Raises ``AgentRunError`` if the backend fails or a check does not pass, ``ValueError``
    for invalid settings and ``OSError`` if a file cannot be read or written.
    """
    repo = Path(repo_root)
    config = load_agent_config() if config is None else config
    backend = _default_backend(config) if backend is None else backend
    publisher = InMemoryPublisher() if publisher is None else publisher
    feedback = redact_secrets(feedback or "")

    # All settings are checked before the backend starts, which takes long.
    session = _open_session(repo, brief, session_path)
    toolset = AtlasToolset(repo, max_file_reads=config.max_file_reads, session=session)
    brief = session.brief if brief is None else brief
    profile = atlas_profile(repo, brief) if profile is None else profile
    graph = toolset._get_graph()
    load_content(repo, brief=brief, session=session, graph=graph)
    names = _REPORTS + (_FIGURES if brief.target in TARGET_SIZES else ())
    _check_destinations(repo, names, publisher, session_path, write_blueprint)
    # The backend knows the areas by the names of the session. A blueprint is saved with their
    # own ones, which stay valid without the session and after another renaming.
    previous = _previous_blueprint(repo, session, session_path)
    if previous is not None:
        previous = _with_new_names(previous, dict(session.overrides.rename_areas))

    context = toolset.get_context()
    spec, warnings, rounds, kept = _generate(
        backend, context, toolset, brief, previous, feedback, config.max_repair_rounds
    )
    spec = _with_new_names(spec, original_names(session))
    artifacts, notices = _render(repo, brief, profile, session, spec, graph=graph)
    notices = kept + notices
    violations = _style_violations(artifacts, profile)
    if violations:
        raise AgentRunError(
            "the artifacts do not follow the design profile: "
            + "; ".join(
                f"{found['artifact']}: [{found['rule']}] {found['message']}" for found in violations
            )
        )
    artifacts[BLUEPRINT_ARTIFACT] = json.dumps(spec, indent=2) + "\n"

    chosen, current = brief.to_dict(), session.brief.to_dict()
    session = refine_session(
        session,
        feedback=feedback,
        brief_patch={key: value for key, value in chosen.items() if value != current[key]},
        artifact_hashes={
            name: _hash(encode_artifact(artifact)) for name, artifact in artifacts.items()
        },
    )
    # Again, as the files may have changed while the backend was at work.
    _check_destinations(repo, artifacts, publisher, session_path, write_blueprint)
    published = publisher.publish(artifacts)
    if isinstance(publisher, LocalDirPublisher):
        older = older_charts(publisher.out_dir, artifacts)
        notices = [*notices, older] if older else notices
    # Last, as neither may tell of artifacts that were never published.
    if write_blueprint:
        write_json(resolve_local(repo) / ARCH_FILENAME, spec)
    if session_path is not None:
        save_session(session, session_path)
    return AgentRunResult(
        session_id=session.session_id,
        rev_id=session.revisions[-1].rev_id,
        backend=getattr(backend, "provider", type(backend).__name__),
        valid=True,
        validation_rounds=rounds,
        style_violations=len(violations),
        artifacts=artifacts,
        publish_result=published,
        summary={
            "project": context["project"]["name"],
            "brief": chosen,
            "warnings": warnings,
            "omitted": len(spec["omitted"]),  # there, as the check requires it
            "notices": notices,
        },
    )


def _default_backend(config: AgentConfig) -> AgentBackend:
    if config.backend == "bedrock-strands":
        # It imports this module, for the handler that runs the agent on AgentCore.
        from atlas.hesperia.strands_backend import StrandsBedrockBackend

        return StrandsBedrockBackend(config)
    return LocalCLIBackend(cast(Literal["claude-cli", "codex-cli"], config.backend), config=config)


def _check_destinations(
    repo: Path,
    names: Iterable[str],
    publisher: ArtifactPublisher,
    session_path: Path | None,
    write_blueprint: bool,
) -> None:
    """Raise ``ValueError`` if files of the run would replace each other or may not be written."""
    others = {}
    if isinstance(publisher, LocalDirPublisher):
        others = {
            f"the artifact {name}": path for name, path in publisher.destinations(names).items()
        }
    if write_blueprint:
        others["the blueprint of the repository"] = resolve_local(repo) / ARCH_FILENAME
    if session_path is None:
        return
    session = path_key(resolve_local(Path(session_path)).resolve())
    for what, path in others.items():
        other = path_key(path.resolve())
        shared = min(len(session), len(other))
        if session[:shared] == other[:shared]:  # the same file, or one inside of the other
            raise ValueError(
                f"the session file {session_path} collides with {what}; "
                "choose another path for the session"
            )


# -- session ---------------------------------------------------------------


def _open_session(repo: Path, brief: AtlasBrief | None, session_path: Path | None) -> AtlasSession:
    if session_path is None or not os.path.lexists(session_path):
        return create_session(repo, brief=load_brief(repo_root=repo) if brief is None else brief)
    session = load_session(session_path)
    if resolve_local(Path(session.repo_root)) != resolve_local(repo):
        raise ValueError(
            f"the session {session_path} is for another repository: {session.repo_root}"
        )
    return session


def _previous_blueprint(
    repo: Path, session: AtlasSession, session_path: Path | None
) -> dict | None:
    """The last blueprint of the session, else the repository's own, if there is one."""
    expected = next(
        (
            revision.artifact_hashes[BLUEPRINT_ARTIFACT]
            for revision in reversed(session.revisions)
            if BLUEPRINT_ARTIFACT in revision.artifact_hashes
        ),
        None,
    )
    if expected is not None and session_path is not None:
        try:
            data = (Path(session_path).parent / BLUEPRINT_ARTIFACT).read_bytes()
        except OSError:
            data = b""
        if _hash(data) == expected:
            return json.loads(data)
    return _redacted(load_arch_spec(repo))


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# -- blueprint -------------------------------------------------------------


def _generate(
    backend: AgentBackend,
    context: dict,
    toolset: AtlasToolset,
    brief: AtlasBrief,
    previous: dict | None,
    feedback: str,
    max_repairs: int,
) -> tuple[dict, list[dict], int, list[str]]:
    """A blueprint without errors, its warnings, the number of rounds, and notices."""
    best: tuple[dict, list[dict]] | None = None
    refusal: dict | None = None  # what the backend is told about its last answer
    problem = ""  # why the last round gave no blueprint without errors
    rounds = 0
    for _ in range(max_repairs + 1):
        rounds += 1
        try:
            answer = backend.generate_blueprint(
                context,
                toolset=toolset,
                brief=brief,
                previous_spec=previous,
                validation_feedback=refusal,
                user_feedback=feedback or None,
            )
            try:
                previous = _redacted(json_copy(answer, "the blueprint"))
            except ValueError as error:
                raise AgentAnswerError(
                    f"the backend did not return a blueprint: {error}"
                ) from error
        except AgentAnswerError as error:
            problem = str(error)
            refusal = {
                "valid": False,
                "warnings": [],
                "errors": [{"level": "error", "rule": "invalid-answer", "message": problem}],
            }
            continue
        except AgentRunError as error:
            if best is None:
                raise
            problem = str(error)
            break
        # Before the check, as the model has no say in this, not even with an invalid value.
        spec = {**previous, "written_by": "agent"}
        refusal = toolset.validate_arch(spec, strict=True, require_omissions=True)
        errors, warnings = refusal["errors"], refusal["warnings"]
        problem = "; ".join(f"[{issue['rule']}] {issue['message']}" for issue in errors)
        if not errors and (best is None or len(warnings) <= len(best[1])):
            best = spec, warnings
        if refusal["valid"]:
            break
    if best is None:
        raise AgentRunError(f"the blueprint is still not valid after {rounds} rounds: {problem}")
    notices = [f"kept the blueprint of an earlier round, as the last one failed: {problem}"]
    return *best, rounds, notices if problem else []


# -- artifacts -------------------------------------------------------------


def _render(
    repo: Path,
    brief: AtlasBrief,
    profile: DesignProfile,
    session: AtlasSession,
    spec: dict,
    *,
    graph: RepoGraph | None = None,
) -> tuple[dict[str, str | bytes], list[str]]:
    """The reports, and the figures if the target is a document or slides, with notices."""
    # Escaped text would hide a secret, so redact content once before rendering.
    content = _redacted(
        load_content(repo, brief=brief, session=session, arch_spec=spec, graph=graph)
    )
    reports = render_reports(content, profile)
    artifacts: dict[str, str | bytes] = {
        name: text if name.endswith(".json") else redact_secrets(text)
        for name, text in reports.items()
    }
    if content.brief.target not in TARGET_SIZES:
        return artifacts, []
    figures, notice = export_figures(content, profile)
    return artifacts | figures, [notice] if notice else []


def _style_violations(artifacts: dict[str, str | bytes], profile: DesignProfile) -> list[dict]:
    return [
        {"artifact": name, **violation.to_dict()}
        for name, artifact in artifacts.items()
        if name.endswith((".html", ".svg"))
        for violation in dione.lint_artifact(encode_artifact(artifact).decode("utf-8"), profile)
    ]
