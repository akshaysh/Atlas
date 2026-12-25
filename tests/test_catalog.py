import hashlib
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import tomllib
import types
import unittest
from pathlib import Path
from unittest import mock

from atlas.catalog import (
    DESIGN_SYSTEM_KIND,
    CatalogBlockedError,
    CatalogConfig,
    CatalogEntry,
    CatalogError,
    CatalogIntegrityError,
    CatalogNotFoundError,
    LocalCatalogResolver,
    S3CatalogResolver,
    artifact_prefix,
    compute_bundle_sha256,
    create_catalog_resolver,
    parse_ref,
    resolve_design_profile,
)
from atlas.output.design import load_profile, load_profile_bytes
from tests.helpers import ROOT, TempDirCase

BASE = "org/brand@1.0.0"
CHILD = "team-a/brand@1.2.0"
OTHER = "team-b/rules@1.0.0"
BUCKET = "example-catalog"
OWNER = "1" * 12
REGION = "eu-west-1"
BASE_DESIGN = {"name": "org", "extends": "parchment", "layout": {"radius": 7}}
CHILD_DESIGN = {"name": "team", "light": {"accent": "#123456"}}


class Catalog:
    """The content of a catalog, keyed by relative path."""

    def __init__(self):
        self.files, self.entries = {}, {}

    def publish(self, ref, files, *, kind=DESIGN_SYSTEM_KIND, manifest=None, **entry):
        """Add an artifact; ``manifest`` overrides or, with None, drops keys of its manifest."""
        namespace, name, version = parse_ref(ref)
        envelope = {
            "schema_version": "1.0",
            "id": f"{namespace}/{name}",
            "version": version,
            "kind": kind,
            "owner": entry.get("owner"),
            "extends": entry.get("extends"),
            **(manifest or {}),
        }
        lines = [f"{key} = {json.dumps(v)}\n" for key, v in envelope.items() if v is not None]
        bundle = {"manifest.toml": "".join(lines).encode(), **files}
        for file_name, content in bundle.items():
            self.files[f"{artifact_prefix(ref)}/{file_name}"] = content
        self.entries[ref] = {
            "ref": ref,
            "kind": kind,
            "files": list(bundle),
            "sha256": compute_bundle_sha256(bundle),
            "status": "active",
        }
        self.update(ref, **entry)

    def publish_design(self, ref, design, **options):
        self.publish(ref, {"design.json": json.dumps(design).encode()}, **options)

    def update(self, ref, /, **changes):
        self.entries[ref].update(changes)
        self.write_index()

    def write_index(self, **changes):
        index = {"schema_version": "1.0", "artifacts": list(self.entries.values()), **changes}
        self.files["index.json"] = json.dumps(index).encode()

    def write_to(self, root):
        for name, content in self.files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)


def make_catalog():
    catalog = Catalog()
    catalog.publish_design(BASE, BASE_DESIGN)
    catalog.publish_design(CHILD, CHILD_DESIGN, extends=BASE, owner="team-a")
    catalog.publish(OTHER, {"profile.toml": b"\n"}, kind="compass.profile")
    return catalog


class S3Error(Exception):
    """Has the interface of botocore's ClientError."""

    def __init__(self, status, code):
        super().__init__(f"{code} for arn:aws:iam::{OWNER}:role/x")
        self.response = {
            "Error": {"Code": code},
            "ResponseMetadata": {"HTTPStatusCode": status},
        }


class FakeS3:
    """Stands in for the boto3 client; serves a catalog below ``prefix``."""

    def __init__(self, catalog, prefix=""):
        self.catalog, self.prefix = catalog, prefix
        self.error = None
        self.calls, self.statuses = [], []

    def get_object(self, **request):
        self.calls.append(request)
        if self.error is not None:
            raise self.error
        content = self.catalog.files.get(request["Key"].removeprefix(self.prefix))
        if content is None or not request["Key"].startswith(self.prefix):
            raise S3Error(404, "NoSuchKey")
        etag = f'"{hashlib.sha256(content).hexdigest()}"'
        if request.get("IfNoneMatch") == etag:
            self.statuses.append(304)
            raise S3Error(304, "304")
        self.statuses.append(200)
        return {"Body": io.BytesIO(content), "ETag": etag}


class HelperTests(unittest.TestCase):
    def test_digest_is_that_of_compass(self):
        files = {
            "b.toml": b"a = 1\r\n",
            "a/guide.md": b"# A\r\n",
            "design.json": b"{}\r\n",
            "empty": b"",
        }
        # Printed by compass.catalog.compute_bundle_sha256 for the same files.
        expected = "10a1c1028f8551b840c7d0c5dc9f68ad931c18fdba776cedc81363723b357aad"
        self.assertEqual(compute_bundle_sha256(files), expected)
        self.assertEqual(compute_bundle_sha256(dict(reversed(files.items()))), expected)
        unix = {**files, "b.toml": b"a = 1\n", "a/guide.md": b"# A\n"}
        self.assertEqual(compute_bundle_sha256(unix), expected)
        self.assertNotEqual(compute_bundle_sha256({**files, "design.json": b"{}\n"}), expected)

    def test_refs(self):
        self.assertEqual(parse_ref(CHILD), ("team-a", "brand", "1.2.0"))
        self.assertEqual(artifact_prefix(CHILD), "artifacts/team-a/brand/1.2.0")
        for ref in (
            None,
            "",
            "brand@1.0.0",
            "org/brand",
            "org/brand@1.0",
            "org/brand@latest",
            "org/brand@1.0.0\n",
            "Org/brand@1.0.0",
            "../brand@1.0.0",
            "org/a/b@1.0.0",
            "org\\brand@1.0.0",
            "org/nul@1.0.0",
            "com1/brand@1.0.0",
        ):
            for function in (parse_ref, artifact_prefix):
                with self.subTest(ref), self.assertRaises(CatalogError):
                    function(ref)

    def test_no_runtime_dependency(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(project["dependencies"], [])
        script = "import sys, atlas.catalog; print({'boto3', 'botocore'} & set(sys.modules))"
        result = subprocess.run(
            [sys.executable, "-B", "-c", script],
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        )
        self.assertEqual(result.stdout.strip(), "set()")


class LocalCase(TempDirCase):
    def setUp(self):
        super().setUp()
        self.folder = self.root / "catalog"
        self.catalog = make_catalog()

    def resolver(self, **options):
        self.catalog.write_to(self.folder)
        return LocalCatalogResolver(self.folder, **options)

    def assert_rejected(self, error, message, ref=CHILD, **options):
        with self.assertRaisesRegex(error, message):
            self.resolver(**options).resolve(ref)


class LocalTests(LocalCase):
    def test_resolves_a_chain(self):
        artifact, parent = self.resolver().resolve_chain(CHILD)
        self.assertEqual((artifact.ref, artifact.extends, artifact.owner), (CHILD, BASE, "team-a"))
        self.assertEqual(set(artifact.files), {"manifest.toml", "design.json"})
        self.assertEqual(artifact.sha256, compute_bundle_sha256(artifact.files))
        self.assertEqual((parent.ref, parent.extends), (BASE, None))
        self.assertEqual(self.resolver().resolve(CHILD), artifact)
        self.assertIsNone(self.resolver().resolve_chain(BASE)[1])

    def test_unknown_artifacts_and_catalogs(self):
        self.assert_rejected(CatalogNotFoundError, "no artifact", "org/brand@9.0.0")
        with self.assertRaisesRegex(CatalogError, "cannot open catalog"):
            LocalCatalogResolver(self.root / "missing").resolve(CHILD)

    def test_kind_has_to_match(self):
        self.assert_rejected(CatalogError, "expected a 'design.system'", OTHER)
        resolver = self.resolver()
        self.assertEqual(resolver.resolve(OTHER, expected_kind="compass.profile").ref, OTHER)
        self.catalog.publish_design(CHILD, CHILD_DESIGN, extends=OTHER)
        self.assert_rejected(CatalogError, "expected a 'design.system'")

    def test_digests_have_to_match(self):
        digest = self.catalog.entries[CHILD]["sha256"]
        self.resolver().resolve(CHILD, expected_sha256=digest.upper())
        with self.assertRaisesRegex(CatalogIntegrityError, "expected '0"):
            self.resolver().resolve(CHILD, expected_sha256="0" * 64)
        for ref in (CHILD, BASE):
            self.catalog = make_catalog()
            self.catalog.files[f"{artifact_prefix(ref)}/design.json"] = b"{}"
            with self.subTest(ref):
                self.assert_rejected(CatalogIntegrityError, f"{ref} has SHA-256")

    def test_manifest_has_to_agree_with_the_index(self):
        for key, value in (
            ("schema_version", "2.0"),
            ("id", "team-a/other"),
            ("version", "1.2.1"),
            ("kind", "compass.profile"),
            ("owner", "team-b"),
            ("extends", None),
            ("min_tool_versoin", "1.0.0"),
        ):
            self.catalog.publish_design(CHILD, CHILD_DESIGN, extends=BASE, manifest={key: value})
            with self.subTest(key):
                self.assert_rejected(CatalogIntegrityError, key)

    def test_tool_version(self):
        manifest = {"min_tool_version": "0.10.0"}
        self.catalog.publish_design(CHILD, CHILD_DESIGN, manifest=manifest)
        self.assert_rejected(CatalogError, "needs tool version 0.10.0", tool_version="0.9.9")
        for version in ("0.10.0", "1.0.0", None):
            artifact = self.resolver(tool_version=version).resolve(CHILD)
            self.assertEqual(artifact.min_tool_version, "0.10.0")
        self.assert_rejected(CatalogError, "X.Y.Z", tool_version="1.0")

    def test_blocking_covers_children_and_existing_resolvers(self):
        for ref in (CHILD, BASE):
            self.catalog = make_catalog()
            resolver = self.resolver()
            resolver.resolve(CHILD)
            self.catalog.update(ref, status="blocked", status_code="CVE", status_message="Bad")
            self.catalog.write_to(self.folder)
            with self.subTest(ref):
                with self.assertRaisesRegex(CatalogBlockedError, re.escape(ref)) as caught:
                    resolver.resolve(CHILD)
                self.assertEqual(caught.exception.status_code, "CVE")
                self.assertEqual(caught.exception.status_message, "Bad")
                self.assertNotIn(CHILD, [entry.ref for entry in resolver.list_artifacts()])

    def test_only_one_level_of_extends(self):
        top = "org/top@1.0.0"
        self.catalog.publish_design(top, {})
        self.catalog.publish_design(BASE, BASE_DESIGN, extends=top)
        self.assert_rejected(CatalogIntegrityError, "must not itself extend")
        self.catalog.publish_design(CHILD, CHILD_DESIGN, extends=CHILD)
        self.assert_rejected(CatalogIntegrityError, "must not itself extend")

    def test_namespaces(self):
        self.assert_rejected(CatalogError, "not allowed", allowed_namespaces=("org",))
        # The parent has to be allowed as well.
        self.assert_rejected(CatalogError, "org/.* not allowed", allowed_namespaces=("team-a",))
        self.resolver(allowed_namespaces=("team-a", "org")).resolve(CHILD)

    def test_lists_artifacts(self):
        resolver = self.resolver()
        self.assertEqual([e.ref for e in resolver.list_artifacts()], [BASE, CHILD, OTHER])
        self.assertEqual(
            resolver.list_artifacts(kind=DESIGN_SYSTEM_KIND)[1],
            CatalogEntry(
                ref=CHILD,
                kind=DESIGN_SYSTEM_KIND,
                files=("manifest.toml", "design.json"),
                sha256=self.catalog.entries[CHILD]["sha256"],
                status="active",
                owner="team-a",
                extends=BASE,
            ),
        )
        limited = self.resolver(allowed_namespaces=("team-b",))
        self.assertEqual([entry.ref for entry in limited.list_artifacts()], [OTHER])
        self.catalog.update(BASE, status="blocked")
        resolver = self.resolver()
        self.assertEqual([entry.ref for entry in resolver.list_artifacts()], [OTHER])
        self.assertEqual(len(resolver.list_artifacts(include_blocked=True)), 3)

    def test_malformed_indexes(self):
        entry = self.catalog.entries[CHILD]
        for content in (
            b"{",
            b"[]",
            b'{"schema_version": "2.0", "artifacts": []}',
            b'{"schema_version": "1.0"}',
            b'{"schema_version": "1.0", "artifacts": [1]}',
            b'{"schema_version": "1.0", "artifacts": [], "artifacts": []}',
            json.dumps({"schema_version": "1.0", "artifacts": [entry, entry]}).encode(),
            json.dumps({"schema_version": "1.0", "artifacts": {BASE: entry}}).encode(),
        ):
            self.catalog.files["index.json"] = content
            with self.subTest(content[:60]):
                self.assert_rejected(CatalogIntegrityError, "index.json")

    def test_malformed_entries(self):
        for key, value in (
            ("ref", "../x@1.0.0"),
            ("kind", None),
            ("sha256", "0"),
            ("status", "Blocked"),
            ("owner", 1),
            ("extends", "../x@1.0.0"),
            ("files", "design.json"),
            ("files", ["design.json"]),
            ("files", ["manifest.toml", "Manifest.toml"]),
        ):
            self.catalog = make_catalog()
            self.catalog.update(CHILD, **{key: value})
            with self.subTest((key, value)):
                self.assert_rejected(CatalogIntegrityError, "index.json")

    def test_index_may_be_keyed_by_ref(self):
        expected = self.resolver().resolve(CHILD)
        for entry in self.catalog.entries.values():
            del entry["ref"]
        self.catalog.write_index(artifacts=self.catalog.entries, updated_at="today")
        self.assertEqual(self.resolver().resolve(CHILD), expected)

    def test_unsafe_file_names(self):
        for name in (
            "",
            ".",
            "../../../../../outside.json",
            "a//b",
            "/etc/passwd",
            "..\\x",
            "C:/x",
            "C:x",
            "//server/share/x",
            "design.json:stream",
            "design.json.",
            "design.json ",
            "nul",
            "a/CON.json",
            "a\x00b",
        ):
            self.catalog.update(CHILD, files=["manifest.toml", "design.json", name])
            with self.subTest(name):
                self.assert_rejected(CatalogIntegrityError, "unsafe file name")


class LinkTests(LocalCase):
    """Creating links needs privileges on Windows, so most of them are simulated."""

    def test_links_below_the_root(self):
        for method in ("is_symlink", "is_junction"):
            for name in ("index.json", "artifacts", "team-a", "1.2.0", "design.json"):

                def is_link(path, name=name):
                    return path.name == name

                with self.subTest((method, name)), mock.patch.object(Path, method, is_link):
                    self.assert_rejected(CatalogIntegrityError, f"contains a link: .*{name}")

    def test_paths_that_resolve_elsewhere(self):
        resolver, resolve = self.resolver(), Path.resolve

        def redirect(path, strict=False):
            return self.root / "other" if path.name == "team-a" else resolve(path, strict=strict)

        with (
            mock.patch.object(Path, "resolve", redirect),
            self.assertRaisesRegex(CatalogIntegrityError, "contains a link: .*team-a"),
        ):
            resolver.resolve(CHILD)

    def test_linked_root(self):
        for method in ("is_symlink", "is_junction"):
            resolver = self.resolver()
            for call in (lambda r=resolver: r.resolve(CHILD), resolver.list_artifacts):
                with (
                    self.subTest(method),
                    mock.patch.object(Path, method, return_value=True),
                    self.assertRaisesRegex(CatalogIntegrityError, "root is a link"),
                ):
                    call()

    def link(self, link, target):
        if os.name == "nt":  # a junction needs no privileges
            command = ["cmd", "/c", "mklink", "/J", str(link), str(target)]
            subprocess.run(command, check=True, capture_output=True)
        else:
            link.symlink_to(target, target_is_directory=True)
        # Remove only the link, so that the cleanup of the folder cannot follow it.
        self.addCleanup(link.rmdir if os.name == "nt" else link.unlink)

    def test_real_links(self):
        self.resolver()
        self.link(self.root / "link", self.folder)
        with self.assertRaisesRegex(CatalogIntegrityError, "root is a link"):
            LocalCatalogResolver(self.root / "link").resolve(CHILD)

        partial = self.root / "partial"
        partial.mkdir()
        (partial / "index.json").write_bytes(self.catalog.files["index.json"])
        self.link(partial / "artifacts", self.folder / "artifacts")
        with self.assertRaisesRegex(CatalogIntegrityError, "contains a link: .*artifacts"):
            LocalCatalogResolver(partial).resolve(CHILD)


class S3Tests(TempDirCase):
    def setUp(self):
        super().setUp()
        self.catalog = make_catalog()
        self.s3 = FakeS3(self.catalog)

    def resolver(self, **options):
        return S3CatalogResolver(BUCKET, client=self.s3, **options)

    def test_same_result_as_a_local_catalog(self):
        self.catalog.write_to(self.root)
        local = LocalCatalogResolver(self.root)
        self.assertEqual(self.resolver().resolve_chain(CHILD), local.resolve_chain(CHILD))
        self.assertEqual(self.resolver().list_artifacts(), local.list_artifacts())

    def test_prefix_and_bucket_owner_are_in_every_request(self):
        self.s3.prefix = "some/prefix/"
        resolver = S3CatalogResolver(
            BUCKET, "/some/prefix/", client=self.s3, expected_bucket_owner=OWNER
        )
        resolver.resolve(CHILD)
        self.assertEqual(len(self.s3.calls), 5)
        for call in self.s3.calls:
            self.assertEqual((call["Bucket"], call["ExpectedBucketOwner"]), (BUCKET, OWNER))
            self.assertTrue(call["Key"].startswith("some/prefix/"))

    def test_index_is_revalidated_and_bundles_are_cached(self):
        resolver = self.resolver()
        first = resolver.resolve_chain(CHILD)
        self.assertNotIn("IfNoneMatch", self.s3.calls[0])
        self.s3.calls.clear()
        self.s3.statuses.clear()
        # Callers cannot alter the cache.
        resolver.resolve(CHILD).files["design.json"] = b""
        self.assertEqual(resolver.resolve_chain(CHILD), first)
        resolver.list_artifacts()
        self.assertEqual([call["Key"] for call in self.s3.calls], ["index.json"] * 3)
        self.assertTrue(all(call["IfNoneMatch"] for call in self.s3.calls))
        self.assertEqual(self.s3.statuses, [304] * 3)

    def test_blocking_takes_effect_right_after_a_cache_hit(self):
        for ref in (CHILD, BASE):
            self.catalog = make_catalog()
            self.s3 = FakeS3(self.catalog)
            resolver = self.resolver()
            resolver.resolve(CHILD)
            self.s3.statuses.clear()
            resolver.resolve(CHILD)
            self.catalog.update(ref, status="blocked")
            for statuses in ([304, 200], [304, 200, 304]):
                with self.subTest(ref), self.assertRaises(CatalogBlockedError):
                    resolver.resolve(CHILD)
                self.assertEqual(self.s3.statuses, statuses)

    def test_corrupt_bundles_are_not_cached(self):
        resolver = self.resolver()
        name = f"{artifact_prefix(CHILD)}/design.json"
        content = self.catalog.files[name]
        self.catalog.files[name] = b"{}"
        with self.assertRaises(CatalogIntegrityError):
            resolver.resolve(CHILD)
        self.catalog.files[name] = content
        resolver.resolve(CHILD)

    def test_errors_are_never_answered_from_the_cache(self):
        resolver = self.resolver()
        resolver.resolve(CHILD)
        for error in (S3Error(403, "AccessDenied"), S3Error(503, "SlowDown"), TimeoutError()):
            self.s3.error = error
            with (
                self.subTest(error),
                self.assertRaisesRegex(CatalogError, "cannot read s3") as caught,
            ):
                resolver.resolve(CHILD)
            self.assertNotIn(OWNER, str(caught.exception))
        # Without a cached index, a 304 makes no sense.
        self.s3.error = S3Error(304, "304")
        with self.assertRaises(CatalogError):
            self.resolver().list_artifacts()

    def test_deadline_interrupts_a_hanging_request(self):
        release = threading.Event()
        self.addCleanup(release.set)
        client = mock.Mock()
        client.get_object.side_effect = lambda **_: release.wait(30)
        config = CatalogConfig("", resolution_deadline_seconds=0.2)
        started = time.monotonic()
        with self.assertRaisesRegex(CatalogError, "did not respond within 0.2"):
            S3CatalogResolver(BUCKET, client=client, config=config).resolve(CHILD)
        self.assertLess(time.monotonic() - started, 10)

    def test_deadline_covers_all_objects_together(self):
        # Each look at the clock takes a second, so the time passes between two objects.
        clock = iter(range(1000))
        config = CatalogConfig("", resolution_deadline_seconds=7)
        with (
            mock.patch("atlas.catalog.time.monotonic", lambda: next(clock)),
            self.assertRaisesRegex(CatalogError, "within 7 seconds"),
        ):
            self.resolver(config=config).resolve(CHILD)
        self.assertIn(len(self.s3.calls), range(1, 5))

    def test_settings(self):
        config = CatalogConfig("", allowed_namespaces=("team-b",), expected_bucket_owner=OWNER)
        with self.assertRaisesRegex(CatalogError, "not allowed"):
            self.resolver(config=config).resolve(CHILD)
        self.resolver(config=config).list_artifacts()
        self.assertEqual(self.s3.calls[0]["ExpectedBucketOwner"], OWNER)
        for args, options in (
            (("",), {}),
            ((f"arn:aws:s3:::{BUCKET}",), {}),
            ((BUCKET, "a/../b"), {}),
            ((BUCKET,), {"expected_bucket_owner": "1"}),
            ((BUCKET,), {"config": CatalogConfig("", resolution_deadline_seconds=0)}),
        ):
            with self.subTest((args, options)), self.assertRaises(CatalogError):
                S3CatalogResolver(*args, client=self.s3, **options)

    def test_factory(self):
        self.assertIsInstance(create_catalog_resolver(CatalogConfig("a/b")), LocalCatalogResolver)
        self.s3.prefix = "a/b/"
        for source in (f"s3://{BUCKET}/a/b", f"S3://{BUCKET}/a/b/"):
            config = CatalogConfig(source, allowed_namespaces=("org",))
            resolver = create_catalog_resolver(config, client=self.s3)
            self.assertEqual([entry.ref for entry in resolver.list_artifacts()], [BASE])
        for source in ("", " ", "https://example.com/x", "s3://", "s3:///prefix"):
            with self.subTest(source), self.assertRaises(CatalogError):
                create_catalog_resolver(CatalogConfig(source))


class ClientTests(unittest.TestCase):
    """How the S3 client is created, with a stand-in for boto3."""

    def setUp(self):
        self.s3 = FakeS3(make_catalog())
        self.boto3 = mock.Mock()
        self.session = self.boto3.Session.return_value
        self.session.client.return_value = self.s3
        self.session.get_credentials.return_value = mock.Mock(method="sso")
        modules = {
            "boto3": self.boto3,
            "botocore": types.ModuleType("botocore"),
            "botocore.config": mock.Mock(Config=dict),
        }
        kept = {k: v for k, v in os.environ.items() if not k.upper().startswith("AWS_")}
        for patch in (
            mock.patch.dict(sys.modules, modules),
            mock.patch.dict(os.environ, kept, clear=True),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def resolver(self, **options):
        options = {"region": REGION, "allowed_regions": (REGION,), **options}
        return create_catalog_resolver(CatalogConfig(f"s3://{BUCKET}", **options))

    def assert_refused(self, message, **options):
        with self.assertRaisesRegex(CatalogError, message):
            self.resolver(**options).list_artifacts()
        self.assertEqual(self.s3.calls, [])

    def test_client_is_created_once_when_needed(self):
        resolver = self.resolver(aws_profile="example")
        self.boto3.Session.assert_not_called()
        resolver.resolve(CHILD)
        resolver.resolve(CHILD)
        self.boto3.Session.assert_called_once_with(profile_name="example", region_name=REGION)
        self.session.client.assert_called_once_with(
            "s3",
            region_name=REGION,
            config={
                "connect_timeout": 5.0,
                "read_timeout": 10.0,
                "retries": {"total_max_attempts": 2},
                "ignore_configured_endpoint_urls": True,
            },
        )

    def test_long_lived_credentials_in_the_environment(self):
        keys = {"AWS_ACCESS_KEY_ID": "x", "AWS_SECRET_ACCESS_KEY": "x"}
        with mock.patch.dict(os.environ, keys):
            self.assert_refused("static AWS access keys")
        with mock.patch.dict(os.environ, {"AWS_BEARER_TOKEN_BEDROCK": "x"}):
            self.assert_refused("AWS_BEARER_TOKEN_BEDROCK is not allowed")
        self.boto3.Session.assert_not_called()
        with mock.patch.dict(os.environ, {**keys, "AWS_SESSION_TOKEN": "x"}):
            self.assertEqual(len(self.resolver().list_artifacts()), 3)

    def test_unusable_credentials(self):
        static = mock.Mock(method="shared-credentials-file", token=None)
        self.session.get_credentials.return_value = static
        self.assert_refused("profile holds static access keys")
        self.session.get_credentials.return_value = None
        self.assert_refused("no AWS credentials found")
        self.session.get_credentials.side_effect = OSError("no profile")
        self.assert_refused("cannot create the S3 client: OSError: no profile")

    def test_region_has_to_be_allowed(self):
        self.assert_refused("explicit region", region=None)
        self.assert_refused("list of allowed regions", allowed_regions=())
        self.assert_refused("list of allowed regions", allowed_regions=REGION)
        self.assert_refused("not in the allowed regions", region="us-east-1")

    def test_boto3_is_optional(self):
        with mock.patch.dict(sys.modules, {"boto3": None}):
            self.assert_refused("needs boto3")


class DesignTests(TempDirCase):
    def setUp(self):
        super().setUp()
        self.catalog = make_catalog()

    def resolve(self, ref=CHILD, **options):
        """Resolve ``ref`` from both kinds of catalog, which have to agree."""
        self.catalog.write_to(self.root)
        remote = S3CatalogResolver(BUCKET, client=FakeS3(self.catalog))
        result = resolve_design_profile(remote, ref, **options)
        local = LocalCatalogResolver(self.root)
        self.assertEqual(resolve_design_profile(local, ref, **options), result)
        return result

    def test_merges_the_chain(self):
        profile, artifact, warnings = self.resolve()
        parent = load_profile_bytes(json.dumps(BASE_DESIGN).encode())
        self.assertEqual(
            profile, load_profile_bytes(json.dumps(CHILD_DESIGN).encode(), parent=parent)
        )
        self.assertEqual((profile.name, profile.layout.radius), ("team", 7))
        self.assertEqual(profile.light.accent, "#123456")
        self.assertEqual(profile.light.paper, load_profile("parchment").light.paper)
        self.assertEqual((artifact.ref, warnings), (CHILD, []))

    def test_without_a_parent(self):
        self.assertEqual(self.resolve(BASE)[0].name, "org")

    def test_expected_digest(self):
        digest = self.catalog.entries[CHILD]["sha256"]
        self.assertEqual(self.resolve(expected_sha256=digest)[1].sha256, digest)
        with self.assertRaises(CatalogIntegrityError):
            self.resolve(expected_sha256="0" * 64)

    def test_deprecation_warnings_cover_the_parent(self):
        self.catalog.update(
            BASE, status="deprecated", status_code="OLD", status_message="Use 2.0.0"
        )
        base = f"{BASE} is deprecated (OLD: Use 2.0.0)"
        self.assertEqual(self.resolve()[2], [base])
        self.catalog.update(CHILD, status="deprecated")
        self.assertEqual(self.resolve()[2], [f"{CHILD} is deprecated", base])

    def test_blocked_parent(self):
        self.catalog.update(BASE, status="blocked")
        with self.assertRaises(CatalogBlockedError):
            self.resolve()

    def test_invalid_designs(self):
        for ref, extends in ((BASE, None), (CHILD, BASE)):
            for files, message in (
                ({}, "has no design.json"),
                ({"design.json": b"{"}, "design.json: cannot read"),
                ({"design.json": b'{"light": {"ink": "x"}}'}, "not a safe CSS color"),
            ):
                self.catalog = make_catalog()
                self.catalog.publish(ref, files, extends=extends)
                with (
                    self.subTest((ref, message)),
                    self.assertRaisesRegex(CatalogIntegrityError, f"{ref}.*{message}"),
                ):
                    self.resolve()
