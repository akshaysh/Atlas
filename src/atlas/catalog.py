"""Resolve versioned artifacts, such as design profiles, from an internal catalog.

A catalog is a directory with one index and one immutable bundle per version::

    index.json
    artifacts/<namespace>/<name>/<version>/manifest.toml
    artifacts/<namespace>/<name>/<version>/...

``index.json`` lists the artifacts. Only ``status`` and its code and message may
change after publication, for example to block a version::

    {
      "schema_version": "1.0",
      "artifacts": [
        {
          "ref": "team-a/brand@1.2.0",
          "kind": "design.system",
          "files": ["manifest.toml", "design.json"],
          "sha256": "<compute_bundle_sha256 of the files>",
          "status": "active",                   (or "deprecated", "blocked")
          "owner": "team-a",                    (optional, as are all below)
          "extends": "org/brand@2.0.0",
          "status_code": "",
          "status_message": ""
        }
      ]
    }

``artifacts`` may instead be an object that maps each ref to its entry, in which case
``ref`` may be left out of the entry.

``manifest.toml`` is the envelope that all kinds of artifact share. The digest covers
it, so it vouches for the index, which must agree with it::

    schema_version = "1.0"
    id = "team-a/brand"
    version = "1.2.0"
    kind = "design.system"
    owner = "team-a"                            # optional, as are all below
    extends = "org/brand@2.0.0"
    min_tool_version = "0.1.0"

An artifact may extend one other of the same kind, which may not extend anything
itself. Paths come only from validated refs and file names, never from a path in the
index.

Unknown keys in a manifest are errors, because a misspelled ``min_tool_version`` would
otherwise go unnoticed. The index may have others, such as ``updated_at``, which are
ignored: the keys that matter are required there or checked against the manifest.

The same layout is supported below a prefix of an S3 bucket.

Compass reads the same catalogs, for other kinds of artifact, so the layout, the digest
and the checks have to stay identical in both tools.

AWS credentials must be temporary, such as those of an SSO profile or an IAM role. Static
access keys and bearer tokens are refused, the region must be on an explicit allowlist, and
endpoints cannot be redirected by configuration. boto3 is optional and is imported only to
create a client.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import tomllib
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from concurrent.futures import Future, wait
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from atlas.output.design import DesignProfile, load_profile_bytes

CATALOG_SCHEMA_VERSION = "1.0"
REF_PATTERN = re.compile(r"^[a-z0-9-]+/[a-z0-9-]+@[0-9]+\.[0-9]+\.[0-9]+$")

INDEX_NAME = "index.json"
MANIFEST_NAME = "manifest.toml"
DESIGN_SYSTEM_KIND = "design.system"
DESIGN_FILE_NAME = "design.json"
STATUSES = ("active", "deprecated", "blocked")

_MANIFEST_KEYS = {
    "schema_version",
    "id",
    "version",
    "kind",
    "owner",
    "extends",
    "min_tool_version",
}
_SHA256 = re.compile(r"[0-9a-f]{64}")
_TOOL_VERSION = re.compile(r"([0-9]{1,9})\.([0-9]{1,9})\.([0-9]{1,9})")
# Excludes backslashes, colons (drives and NTFS streams) and control characters.
_FILE_PART = re.compile(r"[A-Za-z0-9._-]+")
# Windows opens these as devices in any directory, whatever their suffix.
_DEVICE_NAME = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", re.IGNORECASE)

_URL = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*)://(.*)", re.DOTALL)
# Excludes ARNs, which could name a bucket in another region.
_BUCKET = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
_ACCOUNT_ID = re.compile(r"[0-9]{12}")
_READ_CHUNK_BYTES = 64 * 1024

# botocore's names for the sources that only yield temporary credentials. Reading the
# token of these could start a refresh over the network.
_TEMPORARY_CREDENTIAL_METHODS = frozenset(
    {"assume-role", "assume-role-with-web-identity", "container-role", "iam-role", "sso"}
)
# The AWS SDK reads a bearer token for each service from a variable with this prefix.
_BEARER_TOKEN_PREFIX = "AWS_BEARER_TOKEN_"
# Account and access key ids, which AWS puts in its messages.
_AWS_IDS = re.compile(r"(?<!\d)\d{12}(?!\d)|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")


class CatalogError(ValueError):
    """An artifact cannot be used, or the catalog cannot be read."""


class CatalogBlockedError(CatalogError):
    """An artifact, or the one it extends, was blocked by the catalog's owners."""

    def __init__(self, message: str, *, status_code: str = "", status_message: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.status_message = status_message


class CatalogNotFoundError(CatalogError):
    """The index does not list an artifact."""


class CatalogIntegrityError(CatalogError):
    """The catalog is malformed, unsafe, inconsistent or fails verification."""


@dataclass(frozen=True)
class CatalogEntry:
    """What the index says about an artifact; ``files`` holds relative POSIX paths."""

    ref: str
    kind: str
    files: tuple[str, ...]
    sha256: str
    status: str
    owner: str = ""
    extends: str | None = None
    status_code: str = ""
    status_message: str = ""


@dataclass(frozen=True)
class ResolvedArtifact:
    """A verified artifact.

    ``files`` maps relative POSIX paths to content and includes the manifest, so
    ``sha256`` is the digest of exactly these files.
    """

    ref: str
    kind: str
    sha256: str
    status: str
    files: Mapping[str, bytes]
    extends: str | None = None
    owner: str = ""
    status_code: str = ""
    status_message: str = ""
    min_tool_version: str | None = None

    @property
    def deprecation_warning(self) -> str | None:
        """What to tell users of a deprecated artifact; None for any other."""
        if self.status != "deprecated":
            return None
        return f"{self.ref} is deprecated{_status_details(self)}"


@dataclass(frozen=True)
class CatalogConfig:
    """Where a catalog is and how to access it.

    ``source`` is a directory or ``s3://<bucket>[/<prefix>]``.
    The settings from ``expected_bucket_owner`` on apply to remote catalogs only.
    """

    source: str
    allowed_namespaces: tuple[str, ...] = ()
    expected_bucket_owner: str | None = None
    aws_profile: str | None = None
    region: str | None = None
    allowed_regions: tuple[str, ...] = ()
    connect_timeout_seconds: float = 5.0
    read_timeout_seconds: float = 10.0
    max_attempts: int = 2
    resolution_deadline_seconds: float = 20.0


_BundleReader = Callable[[CatalogEntry], Mapping[str, bytes]]


def parse_ref(ref: str) -> tuple[str, str, str]:
    """Return the namespace, name and version of ``<namespace>/<name>@<version>``.

    Raises:
        CatalogError: ``ref`` is malformed or unsafe to use as a path.
    """
    if not isinstance(ref, str) or not REF_PATTERN.fullmatch(ref):
        raise CatalogError(f"invalid artifact ref {ref!r}; expected <namespace>/<name>@<X.Y.Z>")
    namespace, _, rest = ref.partition("/")
    name, _, version = rest.partition("@")
    if _DEVICE_NAME.fullmatch(namespace) or _DEVICE_NAME.fullmatch(name):
        raise CatalogError(f"artifact ref {ref!r} uses a reserved device name")
    return namespace, name, version


def artifact_prefix(ref: str) -> str:
    """Return the POSIX path of an artifact's directory, relative to the catalog."""
    return "artifacts/" + "/".join(parse_ref(ref))


def compute_bundle_sha256(files: Mapping[str, bytes]) -> str:
    """Return the digest of ``files``, keyed by relative POSIX path.

    CRLF counts as LF in TOML and Markdown files, but not in any other, such as JSON. This
    must stay identical to the digest of Compass, which shares the catalog.
    """
    digest = hashlib.sha256()
    for name, content in sorted(files.items()):
        if name.endswith((".toml", ".md")):
            content = content.replace(b"\r\n", b"\n")
        for part in (name.encode("utf-8"), content):
            digest.update(len(part).to_bytes(8, "big"))
            digest.update(part)
    return digest.hexdigest()


class _CatalogResolver(ABC):
    """Resolve artifacts from a catalog, whose storage is up to the subclass.

    ``allowed_namespaces`` limits what may be resolved, extended or listed; empty
    allows all. ``tool_version`` is checked against each artifact's
    ``min_tool_version``; without it, that check is left to the caller.

    The index is checked again for each call, so newly blocked artifacts are noticed.
    """

    def __init__(
        self,
        allowed_namespaces: tuple[str, ...],
        tool_version: str | None,
    ) -> None:
        if tool_version is not None:
            _version_key(tool_version, "tool version")
        self._allowed_namespaces = frozenset(allowed_namespaces)
        self._tool_version = tool_version

    @abstractmethod
    def _open(self) -> tuple[Mapping[str, CatalogEntry], _BundleReader]:
        """Return the current index and a function that reads the files of an entry.

        The function need not verify what it returns.
        """

    def resolve(
        self,
        ref: str,
        *,
        expected_kind: str = DESIGN_SYSTEM_KIND,
        expected_sha256: str | None = None,
    ) -> ResolvedArtifact:
        """Return the artifact ``ref`` alone, after verifying its whole chain.

        Raises the same errors as :meth:`resolve_chain`.
        """
        artifact, _ = self.resolve_chain(
            ref, expected_kind=expected_kind, expected_sha256=expected_sha256
        )
        return artifact

    def resolve_chain(
        self,
        ref: str,
        *,
        expected_kind: str = DESIGN_SYSTEM_KIND,
        expected_sha256: str | None = None,
    ) -> tuple[ResolvedArtifact, ResolvedArtifact | None]:
        """Return the artifact ``ref`` and the one that it extends, if any.

        ``expected_sha256`` pins the digest of ``ref`` itself.

        Raises:
            CatalogBlockedError: Either artifact is blocked.
            CatalogNotFoundError: Either artifact is not listed.
            CatalogIntegrityError: The catalog is malformed or unsafe, a digest or
                manifest does not match, or the extended artifact extends another.
            CatalogError: The ref, namespace, kind or tool version is not
                acceptable, or the catalog cannot be read.
        """
        self._check_allowed(ref)
        entries, read_bundle = self._open()

        entry = _find_entry(entries, ref, expected_kind)
        parent_entry = None
        if entry.extends is not None:
            self._check_allowed(entry.extends)
            parent_entry = _find_entry(entries, entry.extends, expected_kind)
            # This also rules out cycles, including an artifact that extends itself.
            if parent_entry.extends is not None:
                raise CatalogIntegrityError(
                    f"{ref} extends {parent_entry.ref}, which must not itself extend "
                    f"{parent_entry.extends}"
                )

        artifact = self._verify(entry, read_bundle(entry), expected_sha256)
        parent = None
        if parent_entry is not None:
            parent = self._verify(parent_entry, read_bundle(parent_entry))
        return artifact, parent

    def list_artifacts(
        self, *, kind: str | None = None, include_blocked: bool = False
    ) -> list[CatalogEntry]:
        """Return the allowed index entries, in index order, without reading files.

        Unless ``include_blocked``, entries that extend a blocked artifact are left
        out as well, because they cannot be resolved either.
        """
        entries, _ = self._open()
        blocked = {ref for ref, entry in entries.items() if entry.status == "blocked"}
        return [
            entry
            for entry in entries.values()
            if self._is_allowed(entry.ref)
            and kind in (None, entry.kind)
            and (include_blocked or blocked.isdisjoint((entry.ref, entry.extends)))
        ]

    def _is_allowed(self, ref: str) -> bool:
        namespace, _, _ = parse_ref(ref)
        return not self._allowed_namespaces or namespace in self._allowed_namespaces

    def _check_allowed(self, ref: str) -> None:
        if not self._is_allowed(ref):
            raise CatalogError(f"the namespace of {ref} is not allowed")

    def _verify(
        self,
        entry: CatalogEntry,
        files: Mapping[str, bytes],
        expected_sha256: str | None = None,
    ) -> ResolvedArtifact:
        """Verify the ``files`` of ``entry`` and return them as an artifact."""
        sha256 = compute_bundle_sha256(files)
        if sha256 != entry.sha256:
            raise CatalogIntegrityError(
                f"{entry.ref} has SHA-256 {sha256}, but the index says {entry.sha256}"
            )
        if expected_sha256 is not None and sha256 != expected_sha256.strip().lower():
            raise CatalogIntegrityError(
                f"{entry.ref} has SHA-256 {sha256}, expected {expected_sha256!r}"
            )

        min_tool_version = _check_manifest(files[MANIFEST_NAME], entry)
        if min_tool_version is not None and self._tool_version is not None:
            where = f"{entry.ref}: 'min_tool_version'"
            minimum = _version_key(min_tool_version, where)
            if _version_key(self._tool_version, "tool version") < minimum:
                raise CatalogError(
                    f"{entry.ref} needs tool version {min_tool_version} or later; "
                    f"this is {self._tool_version}"
                )
        return ResolvedArtifact(
            ref=entry.ref,
            kind=entry.kind,
            sha256=sha256,
            status=entry.status,
            files=files,
            extends=entry.extends,
            owner=entry.owner,
            status_code=entry.status_code,
            status_message=entry.status_message,
            min_tool_version=min_tool_version,
        )


class LocalCatalogResolver(_CatalogResolver):
    """Resolve artifacts from a catalog directory.

    ``allowed_namespaces`` limits what may be resolved, extended or listed; empty
    allows all. ``tool_version`` is checked against each artifact's
    ``min_tool_version``; without it, that check is left to the caller.

    The index is read again for each call, so newly blocked artifacts are noticed.

    Neither ``root`` nor anything in it may be a symbolic link or Windows junction. The
    directories above ``root`` may be, because they are not part of the catalog.
    """

    def __init__(
        self,
        root: Path,
        *,
        allowed_namespaces: tuple[str, ...] = (),
        tool_version: str | None = None,
    ) -> None:
        super().__init__(allowed_namespaces, tool_version)
        self._root = Path(root)

    def _open(self) -> tuple[Mapping[str, CatalogEntry], _BundleReader]:
        root = self._resolve_root()

        def read_bundle(entry: CatalogEntry) -> dict[str, bytes]:
            prefix = artifact_prefix(entry.ref)
            return {name: _read_file(root, f"{prefix}/{name}") for name in entry.files}

        return _parse_index(_read_file(root, INDEX_NAME)), read_bundle

    def _resolve_root(self) -> Path:
        """Return the canonical root, refusing one that is itself a link."""
        try:
            # Resolving follows links, so this has to come first.
            if _is_link(self._root):
                raise CatalogIntegrityError(f"the catalog root is a link: {self._root}")
            return self._root.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise CatalogError(f"cannot open catalog {self._root}: {exc}") from exc


class S3CatalogResolver(_CatalogResolver):
    """Resolve artifacts from a catalog below ``prefix`` in an S3 bucket.

    The policy options are those of :class:`LocalCatalogResolver`. They and
    ``expected_bucket_owner``, the account id that the bucket must belong to, default to
    the values in ``config``, which also says how to connect; its ``source`` is not
    used. ``client`` replaces the boto3 ``s3`` client, which is otherwise created when
    it is first needed.

    Every call asks S3 whether the index has changed, so newly blocked artifacts are
    noticed at once; without an answer, the call fails. Bundles are immutable, so their
    verified content is kept in memory. A resolver may be used by several threads.

    The deadline covers each call as a whole, including requests that are under way:
    S3 is accessed on a daemon thread, which the call stops waiting for when the time
    is up. An abandoned thread ends with its current network operation, whose own
    timeouts and attempts are those in ``config``, and its result is discarded.
    """

    def __init__(
        self,
        bucket: str,
        prefix: str = "",
        *,
        allowed_namespaces: tuple[str, ...] = (),
        expected_bucket_owner: str | None = None,
        tool_version: str | None = None,
        client: Any = None,
        config: CatalogConfig | None = None,
    ) -> None:
        if not isinstance(bucket, str) or not _BUCKET.fullmatch(bucket):
            raise CatalogError(f"invalid catalog bucket name {bucket!r}")
        prefix = prefix.strip("/")
        if prefix and not {"", ".", ".."}.isdisjoint(prefix.split("/")):
            raise CatalogError(f"invalid catalog prefix {prefix!r}")
        if config is None:
            config = CatalogConfig(source=f"s3://{bucket}/{prefix}")
        if not config.resolution_deadline_seconds > 0:
            raise CatalogError("the catalog's resolution deadline must be positive")
        if expected_bucket_owner is None:
            expected_bucket_owner = config.expected_bucket_owner
        if expected_bucket_owner is not None and not _ACCOUNT_ID.fullmatch(expected_bucket_owner):
            raise CatalogError("the expected bucket owner must be a 12-digit account id")
        super().__init__(
            allowed_namespaces or config.allowed_namespaces,
            tool_version,
        )
        self._bucket = bucket
        self._prefix = f"{prefix}/" if prefix else ""
        self._expected_bucket_owner = expected_bucket_owner
        self._config = config
        self._client = client
        self._client_lock = threading.Lock()
        # An ETag and the index it belongs to, replaced together.
        self._index: tuple[str, Mapping[str, CatalogEntry]] | None = None
        self._bundles: dict[tuple[str, str], Mapping[str, bytes]] = {}

    def _open(self) -> tuple[Mapping[str, CatalogEntry], _BundleReader]:
        deadline = time.monotonic() + self._config.resolution_deadline_seconds

        def read_bundle(entry: CatalogEntry) -> dict[str, bytes]:
            return self._read_bundle(entry, deadline)

        return self._read_index(deadline), read_bundle

    def _read_index(self, deadline: float) -> Mapping[str, CatalogEntry]:
        # Other threads may replace the attribute while this one waits for S3.
        cached = self._index
        result = self._get(INDEX_NAME, deadline, etag=cached[0] if cached else None)
        if result is None:
            assert cached is not None
            return cached[1]
        content, etag = result
        entries = _parse_index(content)
        self._index = (etag, entries) if etag else None
        return entries

    def _read_bundle(self, entry: CatalogEntry, deadline: float) -> dict[str, bytes]:
        key = (entry.ref, entry.sha256)
        files = self._bundles.get(key)
        if files is None:
            prefix = artifact_prefix(entry.ref)
            files = {}
            for name in entry.files:
                result = self._get(f"{prefix}/{name}", deadline)
                assert result is not None
                files[name], _ = result
            if compute_bundle_sha256(files) == entry.sha256:
                self._bundles[key] = files
        # A copy, so that callers cannot alter the cache.
        return dict(files)

    def _get(
        self, name: str, deadline: float, etag: str | None = None
    ) -> tuple[bytes, str | None] | None:
        """Return the content and ETag of an object, or None if it still has ``etag``.

        Raises:
            CatalogError: S3 cannot be used, the request failed or the deadline passed.
        """
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise self._deadline_error()
        future: Future[tuple[bytes, str | None] | None] = Future()

        def fetch() -> None:
            try:
                future.set_result(self._fetch(name, deadline, etag))
            except CatalogError as exc:
                future.set_exception(exc)

        # The timeouts of the client apply to each socket operation and attempt, so they
        # cannot bound the request. Unlike the threads of an executor, a daemon thread
        # does not delay the exit of the process either.
        threading.Thread(target=fetch, name="catalog-s3", daemon=True).start()
        wait([future], timeout=min(remaining, threading.TIMEOUT_MAX))
        if not future.done():
            raise self._deadline_error()
        result = future.result()
        self._check_deadline(deadline)
        return result

    def _fetch(
        self, name: str, deadline: float, etag: str | None
    ) -> tuple[bytes, str | None] | None:
        """Do the work of :meth:`_get`, for as long as the network takes."""
        key = self._prefix + name
        request = {"Bucket": self._bucket, "Key": key}
        if etag is not None:
            request["IfNoneMatch"] = etag
        if self._expected_bucket_owner is not None:
            request["ExpectedBucketOwner"] = self._expected_bucket_owner
        try:
            # Creating the client may use the network too, to find credentials.
            client = self._get_client()
            self._check_deadline(deadline)
            response = client.get_object(**request)
            return self._read_body(response["Body"], deadline), response.get("ETag")
        except CatalogError:
            raise
        except Exception as exc:
            # The errors of botocore cannot be named here, as it may not be installed.
            if etag is not None and _is_not_modified(exc):
                return None
            raise CatalogError(
                f"cannot read s3://{self._bucket}/{key}: {_error_text(exc)}"
            ) from exc

    def _get_client(self) -> Any:
        with self._client_lock:
            if self._client is None:
                self._client = _create_s3_client(self._config)
            return self._client

    def _read_body(self, body: Any, deadline: float) -> bytes:
        chunks = []
        try:
            self._check_deadline(deadline)
            while chunk := body.read(_READ_CHUNK_BYTES):
                chunks.append(chunk)
                self._check_deadline(deadline)
        except CatalogError:
            # Otherwise the connection would stay open. A failure to close must not hide
            # the reason.
            with suppress(Exception):
                body.close()
            raise
        return b"".join(chunks)

    def _check_deadline(self, deadline: float) -> None:
        if time.monotonic() >= deadline:
            raise self._deadline_error()

    def _deadline_error(self) -> CatalogError:
        return CatalogError(
            f"the catalog did not respond within {self._config.resolution_deadline_seconds} seconds"
        )


def create_catalog_resolver(
    config: CatalogConfig, *, tool_version: str | None = None, client: Any = None
) -> LocalCatalogResolver | S3CatalogResolver:
    """Return the resolver for ``config.source``; the catalog is not accessed yet.

    ``client`` replaces the boto3 client of an S3 catalog.

    Raises:
        CatalogError: The source is missing or unsupported, or a setting is invalid.
    """
    source = config.source
    if not source.strip():
        raise CatalogError("the catalog source is empty")
    url = _URL.fullmatch(source)
    if url is None:
        return LocalCatalogResolver(
            Path(source),
            allowed_namespaces=config.allowed_namespaces,
            tool_version=tool_version,
        )
    if url[1].lower() != "s3":
        raise CatalogError(
            f"unsupported catalog source {source!r}; expected a directory or "
            "s3://<bucket>[/<prefix>]"
        )
    bucket, _, prefix = url[2].partition("/")
    return S3CatalogResolver(
        bucket, prefix, tool_version=tool_version, client=client, config=config
    )


def resolve_design_profile(
    resolver: LocalCatalogResolver | S3CatalogResolver,
    ref: str,
    *,
    expected_sha256: str | None = None,
) -> tuple[DesignProfile, ResolvedArtifact, list[str]]:
    """Return the design profile ``ref``, its artifact and any deprecation warnings.

    The profile is merged with the one that the artifact extends, if any. The warnings
    cover both artifacts. ``expected_sha256`` pins the digest of ``ref`` itself.

    Raises:
        CatalogError: An artifact cannot be used, see :meth:`resolve_chain` of the
            resolver, or does not hold a valid design profile.
    """
    artifact, parent = resolver.resolve_chain(
        ref, expected_kind=DESIGN_SYSTEM_KIND, expected_sha256=expected_sha256
    )
    base = _load_design(parent) if parent is not None else None
    profile = _load_design(artifact, base)
    warnings = [
        warning
        for item in (artifact, parent)
        if item is not None and (warning := item.deprecation_warning) is not None
    ]
    return profile, artifact, warnings


def _load_design(artifact: ResolvedArtifact, parent: DesignProfile | None = None) -> DesignProfile:
    content = artifact.files.get(DESIGN_FILE_NAME)
    if content is None:
        raise CatalogIntegrityError(f"{artifact.ref} has no {DESIGN_FILE_NAME}")
    try:
        return load_profile_bytes(content, parent=parent)
    except ValueError as exc:
        raise CatalogIntegrityError(f"{artifact.ref}: {DESIGN_FILE_NAME}: {exc}") from exc


def _error_text(error: Exception) -> str:
    """Describe ``error`` without the account and access key ids in its message."""
    return f"{type(error).__name__}: {_AWS_IDS.sub('<redacted>', str(error))}"


def _check_aws_env() -> None:
    """Refuse an environment with a bearer token or long-lived keys for AWS."""
    # Windows ignores the case of these names.
    present = {name.upper() for name, value in os.environ.items() if value.strip()}
    tokens = sorted(name for name in present if name.startswith(_BEARER_TOKEN_PREFIX))
    if tokens:
        raise CatalogError(f"{tokens[0]} is not allowed; use an AWS SSO profile or an IAM role")
    if {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"} <= present and (
        "AWS_SESSION_TOKEN" not in present
    ):
        raise CatalogError(
            "static AWS access keys (AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY without "
            "AWS_SESSION_TOKEN) are not allowed; use an AWS SSO profile or an IAM role"
        )


def _create_s3_client(config: CatalogConfig) -> Any:
    """Return a boto3 client that uses temporary credentials. S3 is not called.

    Raises:
        CatalogError: The environment or region is refused, boto3 is not installed, or
            AWS credentials are missing, unusable or static.
    """
    _check_aws_env()
    if not config.region:
        raise CatalogError("an S3 catalog requires an explicit region")
    # In a plain string, "in" would also accept any part of an allowed name.
    if not config.allowed_regions or isinstance(config.allowed_regions, str):
        raise CatalogError("an S3 catalog requires a list of allowed regions")
    if config.region not in config.allowed_regions:
        raise CatalogError(
            f"region {config.region!r} is not in the allowed regions: "
            f"{', '.join(config.allowed_regions)}"
        )
    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:
        raise CatalogError("an S3 catalog needs boto3, which is not installed") from exc

    try:
        session = boto3.Session(profile_name=config.aws_profile, region_name=config.region)
        credentials = session.get_credentials()
        # The environment is not the only source of static keys; AWS profiles can hold
        # them too. Unlike temporary credentials, they have no session token.
        is_static = (
            credentials is not None
            and credentials.method not in _TEMPORARY_CREDENTIAL_METHODS
            and not credentials.token
        )
        client = session.client(
            "s3",
            region_name=config.region,
            config=Config(
                connect_timeout=config.connect_timeout_seconds,
                read_timeout=config.read_timeout_seconds,
                retries={"total_max_attempts": config.max_attempts},
                # AWS_ENDPOINT_URL or a profile could send the requests to another host.
                ignore_configured_endpoint_urls=True,
            ),
        )
    except Exception as exc:
        raise CatalogError(f"cannot create the S3 client: {_error_text(exc)}") from exc
    if credentials is None:
        raise CatalogError("no AWS credentials found; use an AWS SSO profile or an IAM role")
    if is_static:
        raise CatalogError(
            "the AWS profile holds static access keys, which are not allowed; use an AWS "
            "SSO profile or an IAM role"
        )
    return client


def _is_not_modified(error: Exception) -> bool:
    """Tell whether ``error`` is how botocore reports the HTTP status 304."""
    response = getattr(error, "response", None)
    if not isinstance(response, dict):
        return False
    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return status == 304 or response.get("Error", {}).get("Code") == "304"


def _status_details(item: CatalogEntry | ResolvedArtifact) -> str:
    details = ": ".join(filter(None, (item.status_code, item.status_message)))
    return f" ({details})" if details else ""


def _find_entry(entries: Mapping[str, CatalogEntry], ref: str, expected_kind: str) -> CatalogEntry:
    """Return the entry for ``ref`` if it has the right kind and is not blocked."""
    entry = entries.get(ref)
    if entry is None:
        raise CatalogNotFoundError(f"the catalog has no artifact {ref}")
    if entry.status == "blocked":
        raise CatalogBlockedError(
            f"{ref} is blocked{_status_details(entry)}",
            status_code=entry.status_code,
            status_message=entry.status_message,
        )
    if entry.kind != expected_kind:
        raise CatalogError(f"{ref} is a {entry.kind!r}, expected a {expected_kind!r}")
    return entry


def _parse_index(content: bytes) -> dict[str, CatalogEntry]:
    """Return the entries of an index by ref, in index order."""
    try:
        index = json.loads(content.decode("utf-8-sig"), object_pairs_hook=_unique_object)
    except (ValueError, RecursionError) as exc:
        raise CatalogIntegrityError(f"{INDEX_NAME}: invalid JSON: {exc}") from exc
    if not isinstance(index, dict):
        raise CatalogIntegrityError(f"{INDEX_NAME} must be an object")
    _check_schema_version(index, INDEX_NAME)

    entries: dict[str, CatalogEntry] = {}
    for table in _entry_tables(index.get("artifacts")):
        entry = _parse_entry(table)
        if entry.ref in entries:
            raise CatalogIntegrityError(f"{INDEX_NAME}: {entry.ref} is listed twice")
        entries[entry.ref] = entry
    return entries


def _entry_tables(artifacts: Any) -> list[dict[str, Any]]:
    """Return the index entries, given as an array or as an object keyed by ref."""
    if not isinstance(artifacts, (list, dict)):
        raise CatalogIntegrityError(
            f"{INDEX_NAME}: 'artifacts' must be an array or an object, "
            f"not {type(artifacts).__name__}"
        )
    tables = list(artifacts.values() if isinstance(artifacts, dict) else artifacts)
    if not all(isinstance(table, dict) for table in tables):
        raise CatalogIntegrityError(f"{INDEX_NAME}: 'artifacts' must contain only objects")
    if isinstance(artifacts, list):
        return tables
    for ref, table in artifacts.items():
        if table.get("ref", ref) != ref:
            raise CatalogIntegrityError(
                f"{INDEX_NAME}: the entry for {ref!r} has 'ref' {table['ref']!r}"
            )
    return [{**table, "ref": ref} for ref, table in artifacts.items()]


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    # Parsers disagree on which duplicate wins, so a status could be hidden.
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("an object repeats a key")
    return result


def _parse_entry(table: dict[str, Any]) -> CatalogEntry:
    ref = _ref(table, "ref", INDEX_NAME)
    where = f"{INDEX_NAME}: {ref}"
    sha256 = _string(table, "sha256", where)
    if not _SHA256.fullmatch(sha256):
        raise CatalogIntegrityError(f"{where}: 'sha256' must be 64 lowercase hex digits")
    status = _string(table, "status", where)
    if status not in STATUSES:
        raise CatalogIntegrityError(
            f"{where}: 'status' must be one of {', '.join(STATUSES)}; got {status!r}"
        )
    return CatalogEntry(
        ref=ref,
        kind=_string(table, "kind", where),
        files=_file_names(table, where),
        sha256=sha256,
        status=status,
        owner=_optional_string(table, "owner", where),
        extends=_optional_ref(table, "extends", where),
        status_code=_optional_string(table, "status_code", where),
        status_message=_optional_string(table, "status_message", where),
    )


def _file_names(table: dict[str, Any], where: str) -> tuple[str, ...]:
    names = table.get("files")
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise CatalogIntegrityError(f"{where}: 'files' must be an array of strings")
    for name in names:
        if not all(map(_is_safe_part, name.split("/"))):
            raise CatalogIntegrityError(f"{where}: unsafe file name {name!r}")
    # Some file systems ignore case, so such names could denote the same file.
    if len({name.lower() for name in names}) != len(names):
        raise CatalogIntegrityError(f"{where}: 'files' has duplicates")
    if MANIFEST_NAME not in names:
        raise CatalogIntegrityError(f"{where}: 'files' must include {MANIFEST_NAME}")
    return tuple(names)


def _is_safe_part(part: str) -> bool:
    """Tell whether a path component is an ordinary name on every platform.

    A trailing dot, which Windows drops, is refused; so are "." and "..".
    """
    return (
        _FILE_PART.fullmatch(part) is not None
        and not part.endswith(".")
        and not _DEVICE_NAME.fullmatch(part)
    )


def _check_manifest(content: bytes, entry: CatalogEntry) -> str | None:
    """Check the manifest against the index and return its ``min_tool_version``."""
    where = f"{entry.ref}: {MANIFEST_NAME}"
    try:
        manifest = tomllib.loads(content.decode("utf-8-sig"))
    except (ValueError, RecursionError) as exc:
        raise CatalogIntegrityError(f"{where}: invalid TOML: {exc}") from exc
    _check_schema_version(manifest, where)
    unknown = sorted(manifest.keys() - _MANIFEST_KEYS)
    if unknown:
        raise CatalogIntegrityError(f"{where}: unknown keys: {', '.join(unknown)}")

    namespace, name, version = parse_ref(entry.ref)
    for key, actual, listed in (
        ("id", _string(manifest, "id", where), f"{namespace}/{name}"),
        ("version", _string(manifest, "version", where), version),
        ("kind", _string(manifest, "kind", where), entry.kind),
        ("owner", _optional_string(manifest, "owner", where), entry.owner),
        ("extends", _optional_ref(manifest, "extends", where), entry.extends),
    ):
        if actual != listed:
            raise CatalogIntegrityError(
                f"{where}: {key!r} is {actual!r}, but the index says {listed!r}"
            )

    if "min_tool_version" not in manifest:
        return None
    min_tool_version = _string(manifest, "min_tool_version", where)
    _version_key(min_tool_version, f"{where}: 'min_tool_version'")
    return min_tool_version


def _is_link(path: Path) -> bool:
    """Tell whether an existing ``path`` is a symbolic link or a Windows junction."""
    return path.is_symlink() or path.is_junction()


def _read_file(root: Path, name: str) -> bytes:
    """Read a file below the resolved ``root``, refusing links at every level."""
    path = root
    try:
        for part in PurePosixPath(name).parts:
            path /= part
            # Resolving also reveals other kinds of reparse point on Windows.
            if _is_link(path) or path.resolve() != path:
                raise CatalogIntegrityError(f"the catalog contains a link: {path}")
        if not path.is_file():
            raise CatalogIntegrityError(f"{path} is missing or not a regular file")
        return path.read_bytes()
    except (OSError, RuntimeError) as exc:
        raise CatalogError(f"cannot read {path}: {exc}") from exc


def _version_key(version: str, where: str) -> tuple[int, ...]:
    match = _TOOL_VERSION.fullmatch(version)
    if match is None:
        raise CatalogError(f"{where} must look like X.Y.Z; got {version!r}")
    return tuple(map(int, match.groups()))


def _check_schema_version(table: dict[str, Any], where: str) -> None:
    version = table.get("schema_version")
    if version != CATALOG_SCHEMA_VERSION:
        raise CatalogIntegrityError(
            f"{where}: unsupported schema_version {version!r}; expected {CATALOG_SCHEMA_VERSION!r}"
        )


def _string(table: dict[str, Any], key: str, where: str) -> str:
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise CatalogIntegrityError(f"{where}: {key!r} must be a non-empty string")
    return value


def _optional_string(table: dict[str, Any], key: str, where: str) -> str:
    value = table.get(key, "")
    if not isinstance(value, str):
        raise CatalogIntegrityError(f"{where}: {key!r} must be a string")
    return value


def _ref(table: dict[str, Any], key: str, where: str) -> str:
    value = _string(table, key, where)
    try:
        parse_ref(value)
    except CatalogError as exc:
        raise CatalogIntegrityError(f"{where}: {key!r}: {exc}") from exc
    return value


def _optional_ref(table: dict[str, Any], key: str, where: str) -> str | None:
    # JSON may spell out a missing parent as null; TOML has no null.
    return None if table.get(key) is None else _ref(table, key, where)
