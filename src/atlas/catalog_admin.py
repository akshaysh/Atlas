"""Validate, publish and block artifacts of an internal catalog, see ``atlas.catalog``.

A bundle is a directory with ``manifest.toml``, ``design.json`` and any further files. It is
published by first writing its files, which never change again, and the index last. So an
interrupted publication leaves nothing that can be resolved, and can simply be repeated.

Nobody else's change to the index is lost: S3 only replaces the version that was read, and a
catalog directory is locked by the file ``index.json.lock`` while it is changed.
"""

from __future__ import annotations

import json
import os
import random
import time
import tomllib
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Protocol

from atlas.cartographer.tools import redact_secrets
from atlas.catalog import (
    CATALOG_SCHEMA_VERSION,
    DESIGN_FILE_NAME,
    DESIGN_SYSTEM_KIND,
    INDEX_NAME,
    MANIFEST_NAME,
    CatalogConfig,
    CatalogEntry,
    CatalogError,
    CatalogIntegrityError,
    CatalogNotFoundError,
    LocalCatalogResolver,
    S3CatalogResolver,
    _check_manifest,
    _error_text,
    _file_names,
    _find_entry,
    _is_link,
    _load_design,
    _optional_ref,
    _optional_string,
    _parse_index,
    _read_file,
    _string,
    artifact_prefix,
    compute_bundle_sha256,
    create_catalog_resolver,
    parse_ref,
)
from atlas.output.design import BUILTIN_PRESETS, DEFAULT_PRESET, load_profile_bytes

REGION_ENV = "ATLAS_CATALOG_REGION"
ALLOWED_REGIONS_ENV = "ATLAS_CATALOG_ALLOWED_REGIONS"
BUCKET_OWNER_ENV = "ATLAS_CATALOG_BUCKET_OWNER"

LOCK_NAME = f"{INDEX_NAME}.lock"
_FIRST_DELAY_SECONDS = 0.1

# Changes the raw index, given also as entries by ref. Returns whether anything changed.
_IndexChange = Callable[[dict[str, Any], dict[str, CatalogEntry]], bool]


def catalog_config(source: str, *, expected_bucket_owner: str | None = None) -> CatalogConfig:
    """Return how to access ``source``; the settings for S3 come from the environment.

    They are ``ATLAS_CATALOG_REGION``, ``ATLAS_CATALOG_ALLOWED_REGIONS`` with commas between
    the regions, and ``ATLAS_CATALOG_BUCKET_OWNER`` unless ``expected_bucket_owner`` is given.
    """
    regions = os.environ.get(ALLOWED_REGIONS_ENV, "").split(",")
    return CatalogConfig(
        source=source,
        expected_bucket_owner=expected_bucket_owner or os.environ.get(BUCKET_OWNER_ENV) or None,
        region=os.environ.get(REGION_ENV) or None,
        allowed_regions=tuple(region.strip() for region in regions if region.strip()),
    )


def validate_design_bundle(
    bundle_dir: Path, *, resolver: Any = None
) -> tuple[CatalogEntry, dict[str, bytes]]:
    """Return the index entry that a bundle would get, and its files by relative POSIX path.

    If the manifest extends another artifact, ``resolver`` has to find it, and the design is
    checked on top of it. Without a resolver, only the bundle itself is checked.

    Raises:
        CatalogError: The bundle is incomplete, unsafe or invalid, seems to hold a secret,
            or extends an artifact that cannot be used.
    """
    files = _read_bundle(Path(bundle_dir))
    _refuse_secrets(files)
    entry = _entry_of(files)
    if entry.kind != DESIGN_SYSTEM_KIND:
        raise CatalogError(f"{entry.ref} is a {entry.kind!r}, expected a {DESIGN_SYSTEM_KIND!r}")

    parent = None
    if entry.extends is not None:
        # Stands in for the parent, whose values cannot make those of the bundle invalid.
        parent = BUILTIN_PRESETS[DEFAULT_PRESET]
        if resolver is not None:
            base = resolver.resolve(entry.extends, expected_kind=DESIGN_SYSTEM_KIND)
            _refuse_grandparent(entry, base.extends)
            parent = _load_design(base)
    try:
        load_profile_bytes(files[DESIGN_FILE_NAME], parent=parent)
    except ValueError as exc:
        raise CatalogIntegrityError(f"{entry.ref}: {DESIGN_FILE_NAME}: {exc}") from exc
    return entry, files


def publish_design_bundle(
    bundle_dir: Path,
    target: Path | str,
    *,
    resolver: Any = None,
    client: Any = None,
    expected_bucket_owner: str | None = None,
    max_index_retries: int = 3,
) -> CatalogEntry:
    """Validate a bundle, add it to the catalog ``target`` and return its index entry.

    ``target`` is a directory, which is created if it is missing, or
    ``s3://<bucket>[/<prefix>]``. ``resolver`` finds what the bundle extends, by default in
    ``target``, which has to list it in any case. ``client`` replaces the boto3 client. If the
    index is in use or changes meanwhile, the update is tried up to ``max_index_retries``
    more times.

    Raises:
        CatalogError: The bundle is not valid, its version is already published, or the
            catalog cannot be read or written.
    """
    catalog = _open_catalog(target, client, expected_bucket_owner)
    entry, files = validate_design_bundle(
        bundle_dir, resolver=catalog if resolver is None else resolver
    )
    store = _store_for(catalog, create=True)
    uploaded = False

    def add(index: dict[str, Any], entries: dict[str, CatalogEntry]) -> bool:
        nonlocal uploaded
        if entry.ref in entries:
            # A write can succeed although its answer is lost; the next try then finds it.
            if uploaded and entries[entry.ref] == entry:
                return False
            raise CatalogError(f"{entry.ref} is already published; publish a new version instead")
        if entry.extends is not None:
            _refuse_grandparent(entry, _find_entry(entries, entry.extends, entry.kind).extends)
        if not uploaded:
            for name, content in files.items():
                store.create(f"{artifact_prefix(entry.ref)}/{name}", content)
            uploaded = True
        table = _table_of(entry)
        if isinstance(index["artifacts"], dict):
            index["artifacts"][entry.ref] = table
        else:
            index["artifacts"].append(table)
        return True

    _update_index(store, add, max_index_retries)
    return entry


def block_catalog_artifact(
    ref: str,
    target: Path | str,
    *,
    status_code: str,
    status_message: str,
    client: Any = None,
    expected_bucket_owner: str | None = None,
    max_index_retries: int = 3,
) -> tuple[CatalogEntry, list[str]]:
    """Block ``ref``, of any kind, in the index of the catalog ``target``.

    Returns the updated entry, and the refs that extend it and are not blocked themselves:
    they cannot be resolved any more either. The options are those of
    :func:`publish_design_bundle`. A blocked artifact can be blocked again for another reason.

    Raises:
        CatalogNotFoundError: The index does not list ``ref``.
        CatalogError: The reason is missing or seems to hold a secret, or the catalog cannot
            be read or written.
    """
    parse_ref(ref)
    reason = {"status_code": status_code, "status_message": status_message}
    for key, value in reason.items():
        if not isinstance(value, str) or not value.strip():
            raise CatalogError(f"{key} must be a non-empty string")
        if redact_secrets(value) != value:
            raise CatalogError(f"{key} seems to contain a secret")
    store = _store_for(_open_catalog(target, client, expected_bucket_owner), create=False)
    result: tuple[CatalogEntry, list[str]] | None = None

    def block(index: dict[str, Any], entries: dict[str, CatalogEntry]) -> bool:
        nonlocal result
        if ref not in entries:
            raise CatalogNotFoundError(f"the catalog has no artifact {ref}")
        blocked = replace(
            entries[ref], status="blocked", status_code=status_code, status_message=status_message
        )
        dependants = [
            entry.ref
            for entry in entries.values()
            if entry.extends == ref and entry.ref != ref and entry.status != "blocked"
        ]
        result = blocked, dependants
        if entries[ref] == blocked:
            return False
        artifacts = index["artifacts"]
        table = (
            artifacts[ref]
            if isinstance(artifacts, dict)
            else next(table for table in artifacts if table["ref"] == ref)
        )
        table.update(status="blocked", **reason)
        return True

    _update_index(store, block, max_index_retries)
    assert result is not None
    return result


# -- Bundles ---------------------------------------------------------------


def _read_bundle(bundle_dir: Path) -> dict[str, bytes]:
    """Return all files of a bundle, refusing links, hidden files, and unsafe or secret names."""
    try:
        root = bundle_dir.resolve(strict=True)
        # First, so that a wrong directory is not read as a whole.
        for required in (MANIFEST_NAME, DESIGN_FILE_NAME):
            if not (root / required).is_file():
                raise CatalogError(f"the bundle {bundle_dir} has no {required}")
        names = []
        for folder, folders, file_names in root.walk(on_error=_raise):
            for name in (*folders, *file_names):
                path = folder / name
                relative = path.relative_to(root).as_posix()
                # First, as any other message about the path repeats it. Folders are checked
                # before what is in them.
                if redact_secrets(relative) != relative:
                    raise CatalogError(
                        "the name of a file or folder in the bundle seems to contain a secret; "
                        "rename it before publishing"
                    )
                if _is_link(path):
                    raise CatalogIntegrityError(f"the bundle contains a link: {relative}")
                if name.startswith("."):
                    raise CatalogError(f"the bundle contains a hidden file or folder: {relative}")
                if name in file_names:
                    names.append(relative)
    except (OSError, RuntimeError) as exc:
        raise CatalogError(f"cannot read the bundle {bundle_dir}: {exc}") from exc
    return {
        name: _read_file(root, name) for name in _file_names({"files": sorted(names)}, "bundle")
    }


def _raise(error: OSError) -> None:
    raise error


def _refuse_secrets(files: dict[str, bytes]) -> None:
    for name, content in files.items():
        # Without the zero bytes, UTF-16 reads like UTF-8 here.
        text = content.replace(b"\0", b"").decode("utf-8", errors="replace")
        if redact_secrets(text) != text:
            # The message must not repeat it.
            raise CatalogError(f"{name} seems to contain a secret; remove it before publishing")


def _entry_of(files: dict[str, bytes]) -> CatalogEntry:
    """Return the entry that the manifest in ``files`` describes."""
    content = files[MANIFEST_NAME]
    try:
        manifest = tomllib.loads(content.decode("utf-8-sig"))
    except (ValueError, RecursionError) as exc:
        raise CatalogIntegrityError(f"{MANIFEST_NAME}: invalid TOML: {exc}") from exc
    artifact_id = _string(manifest, "id", MANIFEST_NAME)
    ref = f"{artifact_id}@{_string(manifest, 'version', MANIFEST_NAME)}"
    parse_ref(ref)
    entry = CatalogEntry(
        ref=ref,
        kind=_string(manifest, "kind", MANIFEST_NAME),
        files=tuple(files),
        sha256=compute_bundle_sha256(files),
        status="active",
        owner=_optional_string(manifest, "owner", MANIFEST_NAME),
        extends=_optional_ref(manifest, "extends", MANIFEST_NAME),
    )
    # What resolving it will check, such as unknown keys.
    _check_manifest(content, entry)
    return entry


def _refuse_grandparent(entry: CatalogEntry, grandparent: str | None) -> None:
    if grandparent is not None:
        raise CatalogIntegrityError(
            f"{entry.ref} extends {entry.extends}, which must not itself extend {grandparent}"
        )


def _table_of(entry: CatalogEntry) -> dict[str, Any]:
    """Return ``entry`` as it is written to the index, without optional keys that are empty."""
    table = {
        "ref": entry.ref,
        "kind": entry.kind,
        "files": list(entry.files),
        "sha256": entry.sha256,
        "status": entry.status,
    }
    optional = {"owner": entry.owner, "extends": entry.extends}
    return table | {key: value for key, value in optional.items() if value}


# -- Storage ---------------------------------------------------------------


class _IndexConflictError(Exception):
    """The index is in use or has changed; the update may be tried again."""


class _Store(Protocol):
    def editing(self) -> Any:
        """Return a context in which the catalog may be changed."""

    def read_index(self) -> tuple[bytes | None, str | None]:
        """Return the index and a tag for its version; None and None if there is none."""

    def create(self, name: str, content: bytes) -> None:
        """Write a file unless it exists, in which case it must have the same content."""

    def write_index(self, content: bytes, tag: str | None) -> None:
        """Replace the index if it still is the version ``tag``."""


def _open_catalog(
    target: Path | str, client: Any, expected_bucket_owner: str | None
) -> LocalCatalogResolver | S3CatalogResolver:
    config = catalog_config(str(target), expected_bucket_owner=expected_bucket_owner)
    return create_catalog_resolver(config, client=client)


def _store_for(catalog: LocalCatalogResolver | S3CatalogResolver, *, create: bool) -> _Store:
    if isinstance(catalog, S3CatalogResolver):
        return _S3Store(catalog)
    if create:
        try:
            catalog._root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise CatalogError(f"cannot create catalog {catalog._root}: {exc}") from exc
    return _LocalStore(catalog._resolve_root())


def _update_index(store: _Store, change: _IndexChange, max_retries: int) -> None:
    """Apply ``change`` to the current index, again if that is in use or was changed."""
    if max_retries < 0:
        raise CatalogError("max_index_retries must not be negative")
    for attempt in range(max_retries + 1):
        try:
            with store.editing():
                content, tag = store.read_index()
                if content is None:
                    index: dict[str, Any] = {
                        "schema_version": CATALOG_SCHEMA_VERSION,
                        "artifacts": [],
                    }
                    entries = {}
                else:
                    entries = _parse_index(content)
                    # The raw index, to keep what the entries do not hold.
                    index = json.loads(content.decode("utf-8-sig"))
                if change(index, entries):
                    updated = (json.dumps(index, indent=2) + "\n").encode()
                    _parse_index(updated)
                    store.write_index(updated, tag)
            return
        except _IndexConflictError as exc:
            if attempt == max_retries:
                raise CatalogError(
                    f"cannot update the index after {attempt + 1} attempt(s): {exc}"
                ) from exc
        # The random part keeps two publishers from meeting again.
        time.sleep(_FIRST_DELAY_SECONDS * 2**attempt * random.uniform(1, 1.5))


def _check_same(name: str, existing: bytes, content: bytes) -> None:
    """Accept what an interrupted publication has left, but nothing else."""
    if compute_bundle_sha256({name: existing}) != compute_bundle_sha256({name: content}):
        raise CatalogError(
            f"{name} already exists with other content and is never overwritten; "
            "publish a new version instead"
        )


class _LocalStore:
    def __init__(self, root: Path) -> None:
        self._root = root

    @contextmanager
    def editing(self) -> Iterator[None]:
        lock = self._root / LOCK_NAME
        try:
            lock.open("x").close()
        except FileExistsError as exc:
            raise _IndexConflictError(
                f"{lock} exists; delete it if no other publication is running"
            ) from exc
        except OSError as exc:
            raise CatalogError(f"cannot lock the catalog: {exc}") from exc
        try:
            yield
        finally:
            lock.unlink(missing_ok=True)

    def read_index(self) -> tuple[bytes | None, str | None]:
        if not os.path.lexists(self._root / INDEX_NAME):
            return None, None
        return _read_file(self._root, INDEX_NAME), None

    def create(self, name: str, content: bytes) -> None:
        if os.path.lexists(self._root / name):
            _check_same(name, _read_file(self._root, name), content)
        else:
            self._write(name, content)

    def write_index(self, content: bytes, tag: str | None) -> None:
        self._write(INDEX_NAME, content)  # the lock keeps others from changing it

    def _write(self, name: str, content: bytes) -> None:
        """Write a file so that a failure leaves any file of this name as it was."""
        path = self._root / name
        temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            folder = self._root
            for part in path.parent.relative_to(self._root).parts:
                folder /= part
                folder.mkdir(exist_ok=True)
                if _is_link(folder) or folder.resolve() != folder:
                    raise CatalogIntegrityError(f"the catalog contains a link: {folder}")
            try:
                temporary.write_bytes(content)
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        except (OSError, RuntimeError) as exc:
            raise CatalogError(f"cannot write {path}: {exc}") from exc


class _S3Store:
    """Reads through the resolver, which has checked the bucket, its owner and the prefix."""

    def __init__(self, catalog: S3CatalogResolver) -> None:
        self._catalog = catalog

    @contextmanager
    def editing(self) -> Iterator[None]:
        yield  # S3 itself refuses to replace a version that was not read

    def read_index(self) -> tuple[bytes | None, str | None]:
        try:
            content, tag = self._read(INDEX_NAME)
        except CatalogError as exc:
            # Not the status 404, which a missing bucket has too.
            if _error_facts(exc.__cause__)[1] in ("NoSuchKey", "404"):
                return None, None
            raise
        if not tag:
            raise CatalogError(f"S3 gave no ETag for {INDEX_NAME}, so it cannot be updated safely")
        return content, tag

    def create(self, name: str, content: bytes) -> None:
        try:
            self._put(name, content, IfNoneMatch="*")
        except _IndexConflictError:
            _check_same(name, self._read(name)[0], content)

    def write_index(self, content: bytes, tag: str | None) -> None:
        condition = {"IfNoneMatch": "*"} if tag is None else {"IfMatch": tag}
        self._put(INDEX_NAME, content, **condition)

    def _read(self, name: str) -> tuple[bytes, str | None]:
        seconds = self._catalog._config.resolution_deadline_seconds
        result = self._catalog._get(name, time.monotonic() + seconds)
        assert result is not None  # only a request with an ETag can have none
        return result

    def _put(self, name: str, content: bytes, **condition: str) -> None:
        catalog = self._catalog
        request = {"Bucket": catalog._bucket, "Key": catalog._prefix + name, "Body": content}
        if catalog._expected_bucket_owner is not None:
            request["ExpectedBucketOwner"] = catalog._expected_bucket_owner
        client = catalog._get_client()
        try:
            client.put_object(**request, **condition)
        except Exception as exc:
            # The errors of botocore cannot be named here, as it may not be installed.
            status, code = _error_facts(exc)
            if status in (409, 412) or code in (
                "ConditionalRequestConflict",
                "PreconditionFailed",
            ):
                raise _IndexConflictError(f"{name} was changed by someone else") from exc
            raise CatalogError(
                f"cannot write s3://{catalog._bucket}/{request['Key']}: {_error_text(exc)}"
            ) from exc


def _error_facts(error: BaseException | None) -> tuple[int | None, str | None]:
    """Return the HTTP status and the error code of a botocore ``ClientError``."""
    response = getattr(error, "response", None)
    if not isinstance(response, dict):
        return None, None
    return (
        response.get("ResponseMetadata", {}).get("HTTPStatusCode"),
        response.get("Error", {}).get("Code"),
    )
