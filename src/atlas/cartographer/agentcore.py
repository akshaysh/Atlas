"""Hosting on AgentCore without access to the repository: the handler, and its client.

The client, a laptop or a CI job, analyzes the repository, checks the blueprint and draws it.
Only the facts of the analysis are sent, and ``hosted_blueprint_handler`` only has a model on
Amazon Bedrock write the blueprint of them. It has no checkout, no tools and no Git credentials,
and it keeps nothing. The model and the region are those of the server: a request cannot name
them. ``AgentCoreBackend`` is the client.

Both sides remove secrets, as neither relies on the other. AWS is only accessed with temporary
credentials, and boto3 is only imported if no client is given.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from importlib import import_module
from typing import Any, cast

from atlas import __version__
from atlas.cartographer.backend import (
    MAX_DETAIL,
    AgentRunError,
    _refuse_constant,
    blueprint_prompt,
    parse_blueprint,
)
from atlas.cartographer.strands_backend import _OutOfTime, _within
from atlas.cartographer.tools import _REDACTED, AtlasToolset, _redacted, redact_secrets
from atlas.catalog import (
    _REFUSED_ENV_PREFIX,
    _SHA256,
    _TEMPORARY_CREDENTIAL_METHODS,
    CatalogConfig,
    CatalogEntry,
    LocalCatalogResolver,
    S3CatalogResolver,
    _BundleReader,
    _CatalogResolver,
    _error_text,
    create_catalog_resolver,
    parse_ref,
    resolve_design_profile,
)
from atlas.common.checks import as_object, as_text
from atlas.project.brief import AtlasBrief

AGENTCORE_PROVIDER = "agentcore"
AGENTCORE_SCHEMA_VERSION = "1.0"
DEFAULT_MAX_PAYLOAD_BYTES = 512 * 1024
DEFAULT_DEADLINE_SECONDS = 600
AGENTCORE_REQUEST_KEYS = frozenset(
    {
        "schema_version",
        "context",
        "brief",
        "previous_spec",
        "validation_feedback",
        "user_feedback",
        "design_ref",
        "expected_design_sha256",
        "trace_id",
        "external_ref",
    }
)

_RESPONSE_KEYS = ("blueprint", "provenance")
_PROVENANCE_KEYS = ("model_id", "design_ref", "design_sha256")
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
_MAX_ID_CHARS = 200
_CONNECT_SECONDS, _ATTEMPTS = 10, 2
_INSTALL_HINT = "run pip install '.[agentcore]' in a checkout of Atlas"
_USE_TEMPORARY = "use an AWS SSO profile or an IAM role"
_RUNTIME_ARN = re.compile(r"arn:aws[a-z-]*:bedrock-agentcore:([a-z0-9-]+):[^:\s]+:runtime/[^\s:]+")
_QUOTING = re.compile(r"[\"'\\]")
_ERROR_CODE = re.compile(r"[A-Za-z0-9.]{1,80}")
# Comes before the instructions that all backends share, which tell of files.
_NO_REPOSITORY = """\
You have no access to the repository: there is no current directory, there are no files to open, \
and you have no tools. Where the instructions below ask you to read files or code, use only the \
facts in "context", "previous_spec" and "validation_feedback" of the input. Never claim to have \
read anything else, and do not guess: list in "omitted" what those facts leave open.

"""


class AgentCoreError(ValueError):
    """A request, a setting or an answer is refused, or the service failed."""


class AgentCoreRunError(AgentCoreError, AgentRunError):
    """The same during a run of the agent, which can then keep an earlier blueprint."""


@dataclass(frozen=True)
class AgentCoreServerConfig:
    """What the operator of the runtime decides. An empty list of models or regions allows none.

    ``catalog`` is where a ``design_ref`` is looked up; without it, a request must not have one.
    ``catalog_allowed_namespaces`` also applies to the design that another one extends; empty
    allows all that the catalog does.
    """

    model_id: str
    region: str
    allowed_models: tuple[str, ...]
    allowed_regions: tuple[str, ...]
    max_payload_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES
    deadline_seconds: float = DEFAULT_DEADLINE_SECONDS
    catalog: CatalogConfig | LocalCatalogResolver | S3CatalogResolver | None = None
    catalog_allowed_namespaces: tuple[str, ...] = ()


@dataclass(frozen=True)
class AgentCoreClientConfig:
    """Which runtime to use. ``design_ref`` is for a server that has a catalog."""

    runtime_arn: str
    region: str
    allowed_regions: tuple[str, ...]
    aws_profile: str | None = None
    deadline_seconds: float = DEFAULT_DEADLINE_SECONDS
    design_ref: str | None = None
    expected_design_sha256: str | None = None


# -- request ---------------------------------------------------------------


def validate_agentcore_request(
    payload: object, *, max_payload_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES
) -> dict:
    """A copy of a valid request, without the keys that are null.

    Raises ``AgentCoreError`` for anything else, such as a key that is not in
    ``AGENTCORE_REQUEST_KEYS``. The message does not quote the content.
    """
    with _refusals("invalid request"):
        data = as_object(payload, "the payload", AGENTCORE_REQUEST_KEYS)
        size = len(_encode(data))
        if size > max_payload_bytes:
            raise ValueError(f"it has {size} bytes, more than {max_payload_bytes}")
        request = {
            key: value for key, value in json.loads(_encode(data)).items() if value is not None
        }
        for key in ("schema_version", "context"):
            if key not in request:
                raise ValueError(f"{key} is missing")
        if request["schema_version"] != AGENTCORE_SCHEMA_VERSION:
            raise ValueError(f"schema_version must be {AGENTCORE_SCHEMA_VERSION!r}")
        for key in ("context", "brief", "previous_spec", "validation_feedback"):
            as_object(request.get(key, {}), key)
        if not isinstance(request.get("user_feedback", ""), str):
            raise ValueError("user_feedback must be a string")
        for key in ("trace_id", "external_ref"):  # which are logged
            if key in request:
                _as_id(request[key], key)
        _check_design(request.get("design_ref"), request.get("expected_design_sha256"))
    return request


def _as_id(value: object, key: str) -> None:
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise ValueError(f"{key} must be a non-empty string that can be printed")
    if len(value) > _MAX_ID_CHARS:
        raise ValueError(f"{key} has more than {_MAX_ID_CHARS} characters")


def _check_design(ref: object, sha256: object) -> None:
    if ref is not None:
        parse_ref(ref)  # type: ignore[arg-type]  # refuses whatever is no string
    if sha256 is None:
        return
    if ref is None:
        raise ValueError("expected_design_sha256 needs a design_ref")
    if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256):
        raise ValueError("expected_design_sha256 must be 64 lowercase hex digits")


# -- server ----------------------------------------------------------------


def hosted_blueprint_handler(
    payload: object,
    config: AgentCoreServerConfig,
    *,
    model_runner: Callable[[str], str] | None = None,
    logger: logging.Logger | None = None,
) -> dict:
    """Have a model write the blueprint for one request, whatever transport it came by.

    ``payload`` has the ``schema_version`` and the ``context``, see ``build_llm_context``. The
    other keys of ``AGENTCORE_REQUEST_KEYS`` are optional. ``model_runner`` replaces Bedrock: it
    gets the prompt, and returns the text of the answer.

    Returns the ``blueprint``, which the caller has to check against the repository, and its
    ``provenance``: the ``model_id``, the ``design_ref`` and the ``design_sha256``. Only
    metadata is logged, and errors do not quote the request or the answer.

    Raises:
        CatalogBlockedError: The design, or the one that it extends, is blocked.
        CatalogError: The design cannot be used for another reason.
        AgentCoreError: The request or ``config`` is not valid, the model failed or did not
            answer with a blueprint, or the time is up.
    """
    start = time.monotonic()
    _check_allowed("model", config.model_id, config.allowed_models)
    _check_allowed("region", config.region, config.allowed_regions)
    _check_deadline(config.deadline_seconds)
    request = _without_secrets(
        validate_agentcore_request(payload, max_payload_bytes=config.max_payload_bytes)
    )
    with _refusals("invalid request"):
        brief = AtlasBrief.from_dict(request.get("brief", {}))
    metadata = {
        "trace_id": request.get("trace_id"),
        "external_ref": request.get("external_ref"),
        "model_id": config.model_id,
        "design_ref": request.get("design_ref"),
    }
    outcome = "failed"
    try:
        design_sha256 = _resolve_design(request, config)
        # Once more as a whole, as the parts were redacted one by one.
        prompt = redact_secrets(
            _NO_REPOSITORY
            + blueprint_prompt(
                request["context"],
                brief,
                0,
                request.get("previous_spec"),
                request.get("validation_feedback"),
                request.get("user_feedback"),
            )
        )
        remaining = config.deadline_seconds - (time.monotonic() - start)
        blueprint = _author(prompt, config, model_runner, remaining)
        outcome = "ok"
    finally:
        metadata |= {
            "duration_ms": round((time.monotonic() - start) * 1000),
            "outcome": outcome,
        }
        (logger or logging.getLogger(__name__)).info("hosted blueprint %s", json.dumps(metadata))
    return {
        "blueprint": blueprint,
        "provenance": {
            "model_id": config.model_id,
            "design_ref": request.get("design_ref"),
            "design_sha256": design_sha256,
        },
    }


def _author(
    prompt: str,
    config: AgentCoreServerConfig,
    model_runner: Callable[[str], str] | None,
    seconds: float,
) -> dict:
    """The blueprint that the model answers with, within ``seconds``."""

    def run() -> str:
        if model_runner is not None:
            return model_runner(prompt)
        return _converse(prompt, config, seconds)

    try:
        if seconds <= 0:
            raise _OutOfTime
        answer = _within(seconds, run)
        if not isinstance(answer, str):
            raise AgentCoreError("the model did not answer with text")
        return parse_blueprint("the model", answer)
    except _OutOfTime:
        raise AgentCoreError(
            f"the model took longer than the {config.deadline_seconds} seconds of the request"
        ) from None
    except AgentCoreError:
        raise
    except AgentRunError as error:  # of parse_blueprint, which does not quote the answer
        raise AgentCoreError(str(error)) from None
    # Whatever botocore or the runner raise. What they say may quote the prompt, and whoever
    # hosts this may log it, so only the kind of the error is passed on.
    except Exception as error:
        raise AgentCoreError(f"the model failed: {_kind(error)}") from None


def _converse(prompt: str, config: AgentCoreServerConfig, seconds: float) -> str:
    client = _create_client("bedrock-runtime", config.region, None, seconds)
    response = client.converse(
        modelId=config.model_id,
        messages=[{"role": "user", "content": [{"text": prompt}]}],
    )
    if response.get("stopReason") == "max_tokens":
        raise AgentCoreError("the answer of the model was cut off, as it is too long")
    # Other blocks hold the reasoning of the model.
    blocks = response["output"]["message"]["content"]
    return "".join(block["text"] for block in blocks if "text" in block)


def _resolve_design(request: dict, config: AgentCoreServerConfig) -> str | None:
    """The digest of the design of the request, once it is known that it may be used."""
    ref = request.get("design_ref")
    if ref is None:
        return None
    if config.catalog is None:
        raise AgentCoreError("the request has a design_ref, but the server has no catalog")
    namespaces = config.catalog_allowed_namespaces
    if isinstance(namespaces, str):  # "in" would also accept a part of a name
        raise AgentCoreError("catalog_allowed_namespaces must be a list")
    resolver = config.catalog
    if isinstance(resolver, CatalogConfig):
        resolver = create_catalog_resolver(resolver, tool_version=__version__)
    _, artifact, _ = resolve_design_profile(
        cast(Any, _LimitedResolver(resolver, namespaces)),
        ref,
        expected_sha256=request.get("expected_design_sha256"),
    )
    return artifact.sha256


class _LimitedResolver(_CatalogResolver):
    """``resolver`` with a second list of namespaces, which does not widen its own.

    ``resolve_chain`` checks both lists for the design and for the one that it extends before it
    reads the files of either.
    """

    def __init__(
        self, resolver: LocalCatalogResolver | S3CatalogResolver, namespaces: tuple[str, ...]
    ) -> None:
        super().__init__(namespaces, resolver._tool_version)
        self._resolver = resolver

    def _open(self) -> tuple[Mapping[str, CatalogEntry], _BundleReader]:
        return self._resolver._open()

    def _is_allowed(self, ref: str) -> bool:
        return super()._is_allowed(ref) and self._resolver._is_allowed(ref)


# -- client ----------------------------------------------------------------


class AgentCoreBackend:
    """Has ``hosted_blueprint_handler`` on an AgentCore Runtime write each blueprint.

    ``client`` replaces the ``bedrock-agentcore`` client of boto3, and ``env`` the environment
    that is checked for static keys. Raises ``AgentCoreError`` for an invalid ``config``.
    """

    provider = AGENTCORE_PROVIDER

    def __init__(
        self,
        config: AgentCoreClientConfig,
        *,
        client: Any = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        with _refusals("invalid AgentCore settings"):
            _check_allowed("region", config.region, config.allowed_regions)
            _check_deadline(config.deadline_seconds)
            _check_design(config.design_ref, config.expected_design_sha256)
            arn = _RUNTIME_ARN.fullmatch(as_text(config.runtime_arn, "the runtime ARN"))
            if arn is None:
                raise ValueError("the runtime ARN is not that of an AgentCore Runtime")
            if arn[1] != config.region:
                raise ValueError(
                    f"the runtime is in the region {arn[1]!r}, but {config.region!r} is set"
                )
        self._config = config
        self._client = client
        self._env = env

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
        """See ``AgentBackend``; ``toolset`` is not used, as the model gets no tools."""
        config = self._config
        # The design is drawn here, and may be the path of a file on this computer.
        about = {key: value for key, value in brief.to_dict().items() if key != "design"}
        given = {
            "schema_version": AGENTCORE_SCHEMA_VERSION,
            "context": context,
            "brief": about,
            "previous_spec": previous_spec,
            "validation_feedback": validation_feedback,
            "user_feedback": user_feedback,
            "design_ref": config.design_ref,
            "expected_design_sha256": config.expected_design_sha256,
            "trace_id": uuid.uuid4().hex,
        }
        try:
            _refuse_static_keys(os.environ if self._env is None else self._env)
            payload = _encode(validate_agentcore_request(_without_secrets(given)))
            answer = _within(config.deadline_seconds, lambda: self._invoke(payload))
            return self._blueprint(answer)
        except _OutOfTime:
            raise AgentCoreRunError(
                f"the AgentCore Runtime took longer than {config.deadline_seconds} seconds"
            ) from None
        except AgentCoreError as error:
            raise AgentCoreRunError(str(error)) from error
        except Exception as error:  # of botocore, which may not be installed
            detail = redact_secrets(_error_text(error))[:MAX_DETAIL]
            raise AgentCoreRunError(f"the AgentCore Runtime failed: {detail}") from error

    def _invoke(self, payload: bytes) -> str:
        config = self._config
        if self._client is None:
            self._client = _create_client(
                "bedrock-agentcore", config.region, config.aws_profile, config.deadline_seconds
            )
        response = self._client.invoke_agent_runtime(
            agentRuntimeArn=config.runtime_arn,
            contentType="application/json",
            accept="application/json",
            payload=payload,
        )
        status = response.get("statusCode", 200)
        if status != 200:
            raise AgentCoreError(f"the AgentCore Runtime answered with the status {status}")
        body = response["response"]
        content = body if isinstance(body, bytes) else body.read(_MAX_RESPONSE_BYTES + 1)
        if len(content) > _MAX_RESPONSE_BYTES:
            raise AgentCoreError(f"the answer has more than {_MAX_RESPONSE_BYTES} bytes")
        return content.decode("utf-8")

    def _blueprint(self, answer: str) -> dict:
        """The blueprint in ``answer``, if that also says what it was asked for."""
        config = self._config
        with _refusals("invalid answer of the AgentCore Runtime"):
            try:
                data = json.loads(answer, parse_constant=_refuse_constant)
            except (ValueError, RecursionError):
                raise ValueError("it is not valid JSON") from None
            data = as_object(data, "the answer", _RESPONSE_KEYS)
            blueprint = as_object(data.get("blueprint"), "blueprint")
            if not blueprint:
                raise ValueError("blueprint is empty")
            origin = as_object(data.get("provenance"), "provenance", _PROVENANCE_KEYS)
            as_text(origin.get("model_id"), "model_id of provenance")
            if origin.get("design_ref") != config.design_ref:
                raise ValueError("provenance has another design_ref than the request")
            sha256 = origin.get("design_sha256")
            if config.design_ref is None:
                if sha256 is not None:
                    raise ValueError("provenance has a design_sha256 without a design_ref")
            elif not isinstance(sha256, str) or not _SHA256.fullmatch(sha256):
                raise ValueError("provenance has no valid design_sha256")
            elif config.expected_design_sha256 not in (None, sha256):
                raise ValueError("provenance has another design_sha256 than expected")
        return blueprint


# -- AWS -------------------------------------------------------------------


def _refuse_static_keys(env: Mapping[str, str]) -> None:
    """Raise ``AgentCoreError`` for a bearer token or long-lived keys, without quoting them."""
    # Windows ignores the case of these names.
    present = {name.upper(): value.strip() for name, value in env.items() if value.strip()}
    for name in sorted(present):
        if name.startswith(_REFUSED_ENV_PREFIX):
            raise AgentCoreError(f"{name} is not allowed; {_USE_TEMPORARY}")
    has_keys = not present.keys().isdisjoint({"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"})
    # Only temporary keys come with a session token, and only long-lived ones start with AKIA.
    if has_keys and (
        "AWS_SESSION_TOKEN" not in present
        or present.get("AWS_ACCESS_KEY_ID", "").startswith("AKIA")
    ):
        raise AgentCoreError(f"static AWS access keys are not allowed; {_USE_TEMPORARY}")


def _create_client(service: str, region: str, profile: str | None, seconds: float) -> Any:
    """A boto3 client with temporary credentials; the service is not called.

    Raises ``AgentCoreError`` if boto3 is not installed or the credentials cannot be used.
    """
    _refuse_static_keys(os.environ)
    try:
        boto3 = import_module("boto3")
        client_config = import_module("botocore.config").Config
    except ImportError as error:
        raise AgentCoreError(f"{service} needs boto3: {_INSTALL_HINT}") from error
    try:
        session = boto3.Session(profile_name=profile, region_name=region)
        credentials = session.get_credentials()
        # An AWS profile can hold static keys too, which have no session token.
        is_static = (
            credentials is not None
            and credentials.method not in _TEMPORARY_CREDENTIAL_METHODS
            and not credentials.token
        )
        client = session.client(
            service,
            region_name=region,
            config=client_config(
                # The answer comes at once, at the end.
                read_timeout=seconds,
                connect_timeout=min(_CONNECT_SECONDS, seconds),
                retries={"total_max_attempts": _ATTEMPTS},
                # AWS_ENDPOINT_URL or a profile could send the requests to another host.
                ignore_configured_endpoint_urls=True,
            ),
        )
    except Exception as error:
        detail = redact_secrets(_error_text(error))[:MAX_DETAIL]
        raise AgentCoreError(f"cannot create the client of {service}: {detail}") from error
    if credentials is None:
        raise AgentCoreError(f"no AWS credentials found; {_USE_TEMPORARY}")
    if is_static:
        raise AgentCoreError(
            f"the AWS profile holds static access keys, which are not allowed; {_USE_TEMPORARY}"
        )
    return client


# -- checks ----------------------------------------------------------------


@contextmanager
def _refusals(what: str) -> Iterator[None]:
    """Raise every ``ValueError`` as an ``AgentCoreError`` that quotes no secret."""
    try:
        yield
    except ValueError as error:
        raise AgentCoreError(f"{what}: {redact_secrets(str(error))[:MAX_DETAIL]}") from None


def _without_secrets(value: Any) -> Any:
    """A copy of JSON data without secrets, also those that only their key tells of."""
    if isinstance(value, dict):
        return {_redacted(key): _without_secret(key, item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_without_secrets(item) for item in value]
    return _redacted(value)


def _without_secret(key: object, value: Any) -> Any:
    """``value`` without secrets, or only the mark of one if ``key`` tells that it is one."""
    value = _without_secrets(value)
    if not isinstance(value, str):
        return value
    # The patterns need the name and the value in one text. Where the value ends is known here,
    # so a quote or a backslash in it must not hide it.
    assignment = f'"{_redacted(key)}": "{_QUOTING.sub("_", value)}"'
    return _REDACTED if redact_secrets(assignment) != assignment else value


def _encode(data: dict) -> bytes:
    """``data`` as it is sent. Raises ``ValueError`` for what is not JSON."""
    try:
        return json.dumps(data, allow_nan=False, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        raise ValueError("it is not valid JSON data") from None


def _check_allowed(what: str, value: str, allowed: tuple[str, ...]) -> None:
    # In a plain string, "in" would also accept any part of an allowed name.
    if not allowed or isinstance(allowed, str):
        raise AgentCoreError(f"a list of allowed {what}s is required")
    if not value or value not in allowed:
        raise AgentCoreError(f"the {what} {value!r} is not allowed; allowed: {', '.join(allowed)}")


def _check_deadline(seconds: float) -> None:
    if isinstance(seconds, bool) or not (0 < seconds < math.inf):
        raise AgentCoreError(f"deadline_seconds must be a positive number: {seconds!r}")


def _kind(error: Exception) -> str:
    """The type of ``error`` and, if AWS raised it, its code."""
    response = getattr(error, "response", None)
    details = response.get("Error") if isinstance(response, dict) else None
    code = details.get("Code") if isinstance(details, dict) else None
    known = isinstance(code, str) and _ERROR_CODE.fullmatch(code)
    return f"{type(error).__name__} ({code})" if known else type(error).__name__
