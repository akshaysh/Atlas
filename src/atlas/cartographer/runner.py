"""The run of the agent: from a repository to published artifacts without anyone's help.

A model only writes the blueprint. Everything else is deterministic: the facts it starts
from, the checks that its blueprint has to pass, and the rendering. Nothing is saved or
published unless all checks pass.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from atlas import datum
from atlas.analysis.models import RepoGraph
from atlas.blueprint.spec import (
    _MAX_DETAILS,
    ARCH_FILENAME,
    FlowchartDiagram,
    architecture_from_blueprint,
    can_be_bypassed,
    flow_from_blueprint,
    load_arch_spec,
    notes_from_blueprint,
)
from atlas.blueprint.validation import _MAX_CHART_NODES, _charts, _with_new_names, denies_bypass
from atlas.cartographer.backend import AgentAnswerError, AgentBackend, AgentRunError
from atlas.cartographer.config import AgentConfig, load_agent_config
from atlas.cartographer.local_cli import LocalCLIBackend
from atlas.cartographer.publish import (
    ArtifactPublisher,
    InMemoryPublisher,
    LocalDirPublisher,
    encode_artifact,
    path_key,
)
from atlas.cartographer.tools import AtlasToolset, _redacted, redact_secrets
from atlas.common.checks import json_copy
from atlas.common.files import resolve_local, write_json
from atlas.output.design import DesignProfile
from atlas.output.export import OPTIONAL_FIGURES, TARGET_SIZES, export_figures, older_charts
from atlas.output.layout_check import check_layout
from atlas.output.reports import atlas_profile, render_reports
from atlas.project.brief import AtlasBrief, load_brief
from atlas.project.content import AtlasContent, load_content, original_names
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
# As many as there can be: the blueprint, which is not written yet, decides on the details
# and on the optional diagrams: swimlane, sequence, data-model, db-schema, state-machine,
# service-blueprint and layers.
_FIGURES = tuple(
    f"{name}.{extension}"
    for extension in ("svg", "png")
    for name in (
        "architecture",
        "flowchart",
        *(f"flowchart-{number}" for number in range(2, 2 + _MAX_DETAILS)),
        *OPTIONAL_FIGURES,
    )
)
_UNREADABLE = ("small-text", "many-crossings")  # what the author of the blueprint can mend
_MOST_DROPPED = 1 / 4  # of the statements about failures and bypasses, in a later blueprint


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
    # omissions, and "notices", which also name each figure that is still hard to read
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
    A figure that cannot be read is a warning as well, and has a notice if it stays so. A later
    blueprint that dropped over a quarter of what it said on failures and bypasses is not used.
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
    own_names = original_names(session)

    def draw(spec: dict) -> dict[str, bytes]:
        spec = _with_new_names(spec, own_names)
        content = _content(repo, brief, session, spec, graph=graph)
        return export_figures(content, profile, png=False)[0]

    spec, warnings, rounds, kept = _generate(
        backend, context, toolset, brief, previous, feedback, config.max_repair_rounds, draw
    )
    spec = _with_new_names(spec, own_names)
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
        from atlas.cartographer.strands_backend import StrandsBedrockBackend

        return StrandsBedrockBackend(config)
    if config.backend == "agentcore":
        # It imports the module above.
        from atlas.cartographer.agentcore import AgentCoreBackend, AgentCoreClientConfig

        return AgentCoreBackend(
            AgentCoreClientConfig(
                runtime_arn=config.agentcore_runtime_arn or "",
                region=config.agentcore_region or config.aws_region or "",
                allowed_regions=config.agentcore_allowed_regions,
                aws_profile=config.aws_profile,
                deadline_seconds=config.timeout_seconds,
            )
        )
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
    draw: Callable[[dict], dict[str, bytes]],
) -> tuple[dict, list[dict], int, list[str]]:
    """A blueprint without errors, its warnings, the number of rounds, and notices.

    ``draw`` makes the figures of a blueprint, which have to be readable.
    """
    best: _Draft | None = None
    most = 0  # statements in any blueprint that was the best, so that they do not fade away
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
        if errors:
            continue
        unreadable, notices = _unreadable(draw(spec))
        draft = _Draft(spec, warnings, refusal["advice"], unreadable, notices, _statements(spec))
        if best is not None and draft.statements < most * (1 - _MOST_DROPPED):
            problem = (
                f"it has only {draft.statements} statements about failures and bypasses, where "
                f"an earlier one had {most}"
            )
            # Back to the blueprint that still has them.
            previous, refusal = best.spec, best.refusal(_dropped(problem))
            continue
        refusal = draft.refusal()
        if best is None or draft.problems <= best.problems:
            best, most = draft, max(most, draft.statements)
        if refusal["valid"]:
            break
    if best is None:
        raise AgentRunError(f"the blueprint is still not valid after {rounds} rounds: {problem}")
    kept = f"kept the blueprint of an earlier round, as the last one failed: {problem}"
    return best.spec, best.warnings, rounds, [*([kept] if problem else []), *best.all_notices()]


@dataclass(frozen=True)
class _Draft:
    """A blueprint without errors, and what is still to improve."""

    spec: dict
    warnings: list[dict]
    advice: list[dict]
    unreadable: list[dict]  # warnings on its figures
    notices: list[str]  # the same, for whoever reads the result
    statements: int

    @property
    def problems(self) -> int:
        return len(self.warnings) + len(self.unreadable)

    def refusal(self, *more: dict) -> dict:
        """What the backend is told, in the form of ``AtlasToolset.validate_arch``."""
        issues = [*self.warnings, *self.unreadable, *more]
        return {"valid": not issues, "errors": [], "warnings": issues, "advice": self.advice}

    def all_notices(self) -> list[str]:
        crowded = [
            f"hard to read: [crowded-flow] {name}: {len(chart.nodes)} nodes, more than "
            f"{_MAX_CHART_NODES}"
            for name, chart in _flow_figures(self.spec)
            if len(chart.nodes) > _MAX_CHART_NODES
        ]
        return self.notices + crowded


def _unreadable(figures: dict[str, bytes]) -> tuple[list[dict], list[str]]:
    """Warnings on what cannot be read in ``figures``, and a notice for each."""
    issues, notices = [], []
    for name, svg in figures.items():
        try:
            found = check_layout(svg.decode("utf-8"), source=name).issues
        except ValueError as error:  # the measure of a figure never fails a run
            notices.append(f"{name} was not checked: {error}")
            continue
        for issue in found:
            if issue.rule in _UNREADABLE:
                message = f"{name}: {issue.message}"
                issues.append({"level": "warning", "rule": issue.rule, "message": message})
                notices.append(f"hard to read: [{issue.rule}] {message}")
    return issues, notices


def _flow_figures(spec: dict) -> list[tuple[str, FlowchartDiagram]]:
    """Each chart of the flow with the name of its figure."""
    flow = flow_from_blueprint(spec["flow"]) if spec.get("flow") else None
    return [
        ("flowchart.svg" if number == 1 else f"flowchart-{number}.svg", chart)
        for number, (_, chart) in enumerate(_charts(flow), 1)
    ]


def _statements(spec: dict) -> int:
    """How much a valid blueprint says about failures and bypasses, wherever it says it.

    These are the ways to a stop in all charts, the omissions of these kinds, and each text on
    how a node or a guarantee can be bypassed. One that denies it does not count, so that the
    author can correct it.
    """
    charts = [chart for _, chart in _flow_figures(spec)]
    notes = notes_from_blueprint(spec)
    exits = 0
    for chart in charts:
        stops = {node.id for node in chart.nodes if node.kind == "stop"}
        exits += sum(edge.kind == "stop" or edge.target in stops for edge in chart.edges)
    bypasses = [node.bypass for chart in charts for node in chart.nodes]
    bypasses += [rule.bypass for rule in notes.guarantees]
    if "nodes" in spec:
        bypasses += [node.bypass for node in architecture_from_blueprint(spec).nodes]
    omissions = [item for item in notes.omitted or () if item.kind in ("failure", "bypass")]
    stated = [text for text in bypasses if can_be_bypassed(text) and not denies_bypass(text)]
    return exits + len(omissions) + len(stated)


def _dropped(problem: str) -> dict:
    return {
        "level": "warning",
        "rule": "dropped-statements",
        "message": f"the last answer is not used: {problem}. 'previous_spec' is that earlier "
        "blueprint again. Move what makes it hard to read into a detail chart or into 'omitted', "
        "and keep every failure, approval, bypass and write",
    }


# -- artifacts -------------------------------------------------------------


def _content(
    repo: Path,
    brief: AtlasBrief,
    session: AtlasSession,
    spec: dict,
    *,
    graph: RepoGraph | None = None,
) -> AtlasContent:
    """What the reports and the figures show, without secrets."""
    # Escaped text would hide a secret, so redact content once before rendering.
    return _redacted(load_content(repo, brief=brief, session=session, arch_spec=spec, graph=graph))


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
    content = _content(repo, brief, session, spec, graph=graph)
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
        for violation in datum.lint_artifact(encode_artifact(artifact).decode("utf-8"), profile)
    ]
