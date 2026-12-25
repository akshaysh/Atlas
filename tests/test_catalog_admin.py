import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from atlas import catalog_admin
from atlas.catalog import (
    CatalogBlockedError,
    CatalogConfig,
    CatalogError,
    CatalogIntegrityError,
    CatalogNotFoundError,
    LocalCatalogResolver,
    artifact_prefix,
    compute_bundle_sha256,
    create_catalog_resolver,
    resolve_design_profile,
)
from atlas.catalog_admin import (
    LOCK_NAME,
    block_catalog_artifact,
    catalog_config,
    publish_design_bundle,
    validate_design_bundle,
)
from atlas.output.design import load_profile
from tests.helpers import TempDirCase, run_cli, write_files
from tests.test_catalog import BUCKET, OWNER, FakeS3, S3Error

BASE = "org/brand@1.0.0"
CHILD = "team-a/brand@1.2.0"
GITHUB_TOKEN = "ghp_" + "a1B2" * 9
SOURCE = f"s3://{BUCKET}/some/prefix"
REASON = {"status_code": "WITHDRAWN", "status_message": "Use 2.0.0"}


class Files:
    """The content of a bucket below a prefix, keyed by relative path."""

    def __init__(self):
        self.files = {}


class WritableS3(FakeS3):
    """Also writes, with the conditions of S3. ``before_put`` is called with each request."""

    def __init__(self):
        super().__init__(Files(), "some/prefix/")
        self.puts, self.before_put, self.after_put = [], None, None

    def put_object(self, *, Bucket, Key, Body, IfMatch=None, IfNoneMatch=None, **options):
        request = {"Bucket": Bucket, "Key": Key, "IfMatch": IfMatch, "IfNoneMatch": IfNoneMatch}
        self.puts.append({**request, **options})
        name, files = Key.removeprefix(self.prefix), self.catalog.files
        if self.before_put is not None:
            self.before_put(name)
        current = files.get(name)
        etag = None if current is None else f'"{hashlib.sha256(current).hexdigest()}"'
        assert IfNoneMatch in (None, "*")
        if (IfNoneMatch and etag) or (IfMatch and IfMatch != etag):
            raise S3Error(412, "PreconditionFailed")
        files[name] = bytes(Body)
        if self.after_put is not None:
            self.after_put(name)
        return {}

    def written(self):
        return [put["Key"].removeprefix(self.prefix) for put in self.puts]


class AdminCase(TempDirCase):
    def setUp(self):
        super().setUp()
        self.folder = self.root / "catalog"
        kept = {k: v for k, v in os.environ.items() if not k.upper().startswith("ATLAS_CATALOG")}
        for patch in (
            mock.patch.dict(os.environ, kept, clear=True),
            mock.patch.object(catalog_admin, "_FIRST_DELAY_SECONDS", 0.01),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def bundle(self, ref=BASE, design=None, *, files=None, **manifest):
        """Write a bundle; a key of the manifest that is None is left out."""
        artifact_id, _, version = ref.partition("@")
        envelope = {
            "schema_version": "1.0",
            "id": artifact_id,
            "version": version,
            "kind": "design.system",
            **manifest,
        }
        folder = self.root / "bundles" / ref.replace("/", "-")
        lines = [f"{key} = {json.dumps(v)}\n" for key, v in envelope.items() if v is not None]
        design = {"name": "org", "layout": {"radius": 7}} if design is None else design
        write_files(
            folder,
            {"manifest.toml": "".join(lines), "design.json": json.dumps(design), **(files or {})},
        )
        return folder

    def child(self, **options):
        design = {"name": "team", "light": {"accent": "#123456"}}
        return self.bundle(CHILD, design, extends=BASE, owner="team-a", **options)


class ValidateTests(AdminCase):
    def assert_invalid(self, message, bundle, **options):
        with self.assertRaisesRegex(CatalogError, message) as caught:
            validate_design_bundle(bundle, **options)
        return str(caught.exception)

    def test_entry_and_files(self):
        entry, files = validate_design_bundle(self.child(files={"docs/guide.md": "# Guide\n"}))
        self.assertEqual(entry.files, ("design.json", "docs/guide.md", "manifest.toml"))
        self.assertEqual((tuple(files), entry.sha256), (entry.files, compute_bundle_sha256(files)))
        self.assertEqual(
            (entry.ref, entry.kind, entry.status, entry.owner, entry.extends),
            (CHILD, "design.system", "active", "team-a", BASE),
        )

    def test_invalid_manifests(self):
        for changes, message in (
            ({"kind": "compass.profile"}, "expected a 'design.system'"),
            ({"kind": None}, "'kind' must be"),
            ({"version": "1.0"}, "invalid artifact ref"),
            ({"id": "../x"}, "invalid artifact ref"),
            ({"schema_version": "2.0"}, "schema_version"),
            ({"min_tool_versoin": "1.0.0"}, "unknown keys: min_tool_versoin"),
            ({"extends": "x"}, "'extends'"),
        ):
            with self.subTest(changes):
                self.assert_invalid(message, self.bundle(**changes))
        bundle = self.bundle()
        (bundle / "manifest.toml").write_text("=", encoding="utf-8")
        self.assert_invalid("invalid TOML", bundle)

    def test_invalid_designs(self):
        color = {"light": {"ink": "red;}"}}
        for bundle in (self.bundle(design=color), self.bundle(CHILD, color, extends=BASE)):
            self.assert_invalid("design.json: .*not a safe CSS color", bundle)
        self.assert_invalid("not a built-in preset", self.bundle(design={"extends": "x.json"}))

    def test_incomplete_bundles(self):
        for name in ("manifest.toml", "design.json"):
            bundle = self.bundle()
            (bundle / name).unlink()
            self.assert_invalid(f"has no {name}", bundle)
        self.assert_invalid("cannot read the bundle", self.root / "missing")

    def test_secrets(self):
        for name in ("design.json", "docs/guide.md"):
            bundle = self.bundle(files={"docs/guide.md": "x"})
            for encoding in ("utf-8", "utf-16"):
                (bundle / name).write_text(f"key {GITHUB_TOKEN}", encoding=encoding)
                with self.subTest((name, encoding)):
                    message = self.assert_invalid(f"{name} seems to contain a secret", bundle)
                    self.assertNotIn(GITHUB_TOKEN, message)

    def test_secrets_in_names(self):
        for number, name in enumerate(
            (
                f"{GITHUB_TOKEN}.txt",
                f"docs/{GITHUB_TOKEN}.md",
                f"{GITHUB_TOKEN}/guide.md",
                # These are refused for another reason too, which must not repeat the name.
                f".{GITHUB_TOKEN}",
                f"a {GITHUB_TOKEN}.md",
            )
        ):
            bundle = self.bundle(f"org/names@1.0.{number}", files={name: "x"})
            with self.subTest(number):
                message = self.assert_invalid("name of a file or folder .* a secret", bundle)
                self.assertNotIn(GITHUB_TOKEN, message)
        with mock.patch.object(Path, "is_symlink", lambda path: GITHUB_TOKEN in path.name):
            message = self.assert_invalid("name of a file or folder .* a secret", bundle)
        self.assertNotIn(GITHUB_TOKEN, message)

    def test_unsafe_files(self):
        self.assert_invalid("hidden file or folder: .env", self.bundle(files={".env": "x"}))
        self.assert_invalid("unsafe file name 'a b.md'", self.bundle(CHILD, files={"a b.md": "x"}))
        bundle = self.bundle("org/links@1.0.0", files={"docs/guide.md": "x"})
        for name in ("docs", "guide.md"):
            # Creating links needs privileges on Windows.
            with (
                self.subTest(name),
                mock.patch.object(Path, "is_symlink", lambda path, name=name: path.name == name),
            ):
                self.assert_invalid(f"contains a link: .*{name}", bundle)

    def test_parents(self):
        publish_design_bundle(self.bundle(), self.folder)
        resolver = LocalCatalogResolver(self.folder)
        self.assertEqual(validate_design_bundle(self.child(), resolver=resolver)[0].ref, CHILD)
        publish_design_bundle(self.child(), self.folder)
        third = "team-b/brand@1.0.0"
        self.assert_invalid(
            "must not itself extend", self.bundle(third, extends=CHILD), resolver=resolver
        )
        self.assert_invalid(
            "no artifact", self.bundle(third, extends="org/none@1.0.0"), resolver=resolver
        )
        block_catalog_artifact(BASE, self.folder, **REASON)
        with self.assertRaises(CatalogBlockedError):
            validate_design_bundle(self.child(), resolver=resolver)


class LocalTests(AdminCase):
    def test_publish_and_resolve(self):
        publish_design_bundle(self.bundle(), self.folder)
        entry = publish_design_bundle(self.child(), str(self.folder))
        resolver = LocalCatalogResolver(self.folder)
        self.assertEqual([e.ref for e in resolver.list_artifacts()], [BASE, CHILD])
        self.assertEqual(resolver.list_artifacts()[1], entry)
        profile, artifact, _ = resolve_design_profile(resolver, CHILD)
        self.assertEqual((profile.name, profile.layout.radius), ("team", 7))
        self.assertEqual(artifact.sha256, entry.sha256)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["artifacts", "index.json"])

    def test_versions_are_never_replaced(self):
        publish_design_bundle(self.bundle(), self.folder)
        before = (self.folder / "index.json").read_bytes()
        for design in (None, {"name": "other"}):
            with self.assertRaisesRegex(CatalogError, "already published"):
                publish_design_bundle(self.bundle(design=design), self.folder)
        self.assertEqual((self.folder / "index.json").read_bytes(), before)
        resolve_design_profile(LocalCatalogResolver(self.folder), BASE)

    def test_an_invalid_bundle_changes_nothing(self):
        for bundle in (
            self.bundle(design={"light": {"ink": "x"}}),
            self.child(),
            self.bundle("org/x@1.0.0", files={f"{GITHUB_TOKEN}.txt": "x"}),
        ):
            with self.assertRaises(CatalogError):
                publish_design_bundle(bundle, self.folder)
            self.assertFalse(self.folder.exists())

    def test_the_target_has_to_list_the_parent(self):
        publish_design_bundle(self.bundle(), self.root / "elsewhere")
        with self.assertRaises(CatalogNotFoundError):
            publish_design_bundle(
                self.child(), self.folder, resolver=LocalCatalogResolver(self.root / "elsewhere")
            )

    def test_an_interrupted_publication_is_resumed(self):
        bundle, replace = self.bundle(), os.replace

        def fail_for_index(source, target):
            if Path(target).name == "index.json":
                raise OSError("disk full")
            replace(source, target)

        with (
            mock.patch("atlas.catalog_admin.os.replace", fail_for_index),
            self.assertRaisesRegex(CatalogError, "disk full"),
        ):
            publish_design_bundle(bundle, self.folder)
        self.assertEqual([path.name for path in self.folder.iterdir()], ["artifacts"])
        # What is there is immutable, even if no index lists it yet.
        with self.assertRaisesRegex(CatalogError, "already exists with other content"):
            publish_design_bundle(self.bundle(design={"name": "other"}), self.folder)
        publish_design_bundle(self.bundle(), self.folder)
        resolve_design_profile(LocalCatalogResolver(self.folder), BASE)

    def test_block(self):
        publish_design_bundle(self.bundle(), self.folder)
        publish_design_bundle(self.child(), self.folder)
        entry, dependants = block_catalog_artifact(BASE, self.folder, **REASON)
        self.assertEqual((entry.status, entry.status_code), ("blocked", "WITHDRAWN"))
        self.assertEqual(dependants, [CHILD])
        for ref in (BASE, CHILD):
            with self.assertRaisesRegex(CatalogBlockedError, "WITHDRAWN: Use 2.0.0"):
                LocalCatalogResolver(self.folder).resolve(ref)
        block_catalog_artifact(CHILD, self.folder, **REASON)
        self.assertEqual(block_catalog_artifact(BASE, self.folder, **REASON), (entry, []))

    def test_block_rejects(self):
        publish_design_bundle(self.bundle(), self.folder)
        before = (self.folder / "index.json").read_bytes()
        for ref, changes, message in (
            (CHILD, {}, "no artifact"),
            ("x", {}, "invalid artifact ref"),
            (BASE, {"status_code": " "}, "status_code must be"),
            (BASE, {"status_message": GITHUB_TOKEN}, "seems to contain a secret"),
        ):
            with self.subTest(message), self.assertRaisesRegex(CatalogError, message):
                block_catalog_artifact(ref, self.folder, **{**REASON, **changes})
        self.assertEqual((self.folder / "index.json").read_bytes(), before)
        with self.assertRaisesRegex(CatalogError, "cannot open catalog"):
            block_catalog_artifact(BASE, self.root / "missing", **REASON)
        self.assertFalse((self.root / "missing").exists())

    def test_the_rest_of_the_index_is_kept(self):
        publish_design_bundle(self.bundle(), self.folder)
        path = self.folder / "index.json"
        index = json.loads(path.read_bytes())
        entry = {**index["artifacts"][0], "note": "x"}
        for artifacts in ([entry], {BASE: entry}):
            path.write_text(
                json.dumps({**index, "artifacts": artifacts, "updated_at": "today"}),
                encoding="utf-8",
            )
            ref = f"org/more@1.0.{len(list(self.folder.glob('artifacts/org/more/*')))}"
            publish_design_bundle(self.bundle(ref), self.folder)
            block_catalog_artifact(BASE, self.folder, **REASON)
            result = json.loads(path.read_bytes())
            kept = result["artifacts"]
            self.assertEqual((result["updated_at"], type(kept)), ("today", type(artifacts)))
            first = kept[0] if isinstance(kept, list) else kept[BASE]
            self.assertEqual(first, {**entry, "status": "blocked", **REASON})
            self.assertEqual(len(LocalCatalogResolver(self.folder).list_artifacts()), 1)

    def test_a_locked_catalog(self):
        self.folder.mkdir()
        lock = self.folder / LOCK_NAME
        lock.touch()
        with self.assertRaisesRegex(CatalogError, r"after 2 attempt.*index\.json\.lock exists"):
            publish_design_bundle(self.bundle(), self.folder, max_index_retries=1)
        self.assertTrue(lock.exists())
        with mock.patch.object(catalog_admin.time, "sleep", lambda _: lock.unlink()):
            publish_design_bundle(self.bundle(), self.folder)

    def test_concurrent_publications(self):
        bundles = [self.bundle(f"org/brand@1.0.{number}") for number in range(6)]
        with ThreadPoolExecutor(len(bundles)) as pool:
            list(
                pool.map(
                    lambda b: publish_design_bundle(b, self.folder, max_index_retries=9), bundles
                )
            )
        self.assertEqual(len(LocalCatalogResolver(self.folder).list_artifacts()), len(bundles))

    def test_links_in_the_catalog(self):
        publish_design_bundle(self.bundle(), self.folder)
        outside = self.root / "outside"
        resolve = Path.resolve

        def redirect(path, strict=False):
            return outside if path.name == "team-a" else resolve(path, strict=strict)

        with (
            mock.patch.object(Path, "resolve", redirect),
            self.assertRaisesRegex(CatalogIntegrityError, "contains a link: .*team-a"),
        ):
            publish_design_bundle(self.child(), self.folder)


class S3Tests(AdminCase):
    def setUp(self):
        super().setUp()
        self.s3 = WritableS3()

    def publish(self, bundle, **options):
        return publish_design_bundle(bundle, SOURCE, client=self.s3, **options)

    def resolver(self):
        return create_catalog_resolver(CatalogConfig(SOURCE), client=self.s3)

    def test_publish_and_block(self):
        self.publish(self.bundle(), expected_bucket_owner=OWNER)
        prefix = artifact_prefix(BASE)
        self.assertEqual(
            self.s3.written(), [f"{prefix}/design.json", f"{prefix}/manifest.toml", "index.json"]
        )
        self.assertTrue(all(put["IfNoneMatch"] == "*" for put in self.s3.puts))
        for call in (*self.s3.puts, *self.s3.calls):
            self.assertEqual((call["Bucket"], call["ExpectedBucketOwner"]), (BUCKET, OWNER))
        self.publish(self.child())
        self.assertTrue(self.s3.puts[-1]["IfMatch"])
        self.assertEqual(resolve_design_profile(self.resolver(), CHILD)[0].layout.radius, 7)
        _, dependants = block_catalog_artifact(BASE, SOURCE, client=self.s3, **REASON)
        self.assertEqual(dependants, [CHILD])
        self.assertTrue(self.s3.puts[-1]["IfMatch"])
        with self.assertRaises(CatalogBlockedError):
            self.resolver().resolve(CHILD)

    def test_a_secret_in_a_name_is_not_uploaded(self):
        with self.assertRaisesRegex(CatalogError, "seems to contain a secret") as caught:
            self.publish(self.bundle(files={f"{GITHUB_TOKEN}.txt": "x"}))
        self.assertNotIn(GITHUB_TOKEN, str(caught.exception))
        self.assertEqual(self.s3.puts, [])

    def test_versions_are_never_replaced(self):
        self.publish(self.bundle())
        self.s3.puts.clear()
        with self.assertRaisesRegex(CatalogError, "already published"):
            self.publish(self.bundle())
        self.assertEqual(self.s3.puts, [])

    def test_an_interrupted_publication_is_resumed(self):
        def fail(name):
            if name == "index.json":
                raise S3Error(503, "SlowDown")

        self.s3.before_put = fail
        with self.assertRaisesRegex(CatalogError, "cannot write s3://.*SlowDown") as caught:
            self.publish(self.bundle())
        self.assertNotIn(OWNER, str(caught.exception))
        self.s3.before_put = None
        with self.assertRaisesRegex(CatalogError, "already exists with other content"):
            self.publish(self.bundle(design={"name": "other"}))
        self.publish(self.bundle())
        self.resolver().resolve(BASE)

    def test_changes_of_others_are_kept(self):
        self.publish(self.bundle())
        other = "org/other@1.0.0"

        def interfere(name):
            if name == "index.json":
                self.s3.before_put = None
                self.publish(self.bundle(other))

        self.s3.before_put = interfere
        self.publish(self.child())
        self.assertEqual([e.ref for e in self.resolver().list_artifacts()], [BASE, other, CHILD])
        self.s3.before_put = interfere
        other = "org/other@1.0.1"
        block_catalog_artifact(CHILD, SOURCE, client=self.s3, **REASON)
        self.assertEqual(len(self.resolver().list_artifacts(include_blocked=True)), 4)

    def test_a_parent_that_is_blocked_meanwhile(self):
        self.publish(self.bundle())

        def interfere(name):
            if name == "index.json":
                self.s3.before_put = None
                block_catalog_artifact(BASE, SOURCE, client=self.s3, **REASON)

        self.s3.before_put = interfere
        with self.assertRaises(CatalogBlockedError):
            self.publish(self.child())
        self.assertEqual(len(self.resolver().list_artifacts(include_blocked=True)), 1)

    def test_retries_are_limited(self):
        def conflict(name):
            if name == "index.json":
                raise S3Error(409, "ConditionalRequestConflict")

        self.s3.before_put = conflict
        with self.assertRaisesRegex(CatalogError, "after 3 attempt"):
            self.publish(self.bundle(), max_index_retries=2)
        self.assertEqual(self.s3.written().count("index.json"), 3)
        self.assertEqual(len(self.s3.puts), 5)  # the files are uploaded once
        with self.assertRaisesRegex(CatalogError, "negative"):
            self.publish(self.bundle(), max_index_retries=-1)

    def test_a_write_whose_answer_was_lost(self):
        def lose_answer(name):
            if name == "index.json":  # the client tries again and finds its own write
                self.s3.after_put = None
                raise S3Error(412, "PreconditionFailed")

        self.s3.after_put = lose_answer
        self.publish(self.bundle())
        self.assertEqual(len(self.resolver().list_artifacts()), 1)

    def test_an_unreadable_index_is_not_a_missing_one(self):
        for error in (S3Error(403, "AccessDenied"), S3Error(404, "NoSuchBucket")):
            self.s3.error = error
            with self.subTest(error), self.assertRaisesRegex(CatalogError, "cannot read"):
                self.publish(self.bundle())
        self.assertEqual(self.s3.puts, [])

    def test_settings_come_from_the_environment(self):
        self.assertEqual(catalog_config("x"), CatalogConfig("x"))
        env = {
            "ATLAS_CATALOG_REGION": "eu-west-1",
            "ATLAS_CATALOG_ALLOWED_REGIONS": "eu-west-1, us-east-1,",
            "ATLAS_CATALOG_BUCKET_OWNER": OWNER,
        }
        with mock.patch.dict(os.environ, env):
            config = catalog_config(SOURCE)
            given = catalog_config("", expected_bucket_owner="2")
        self.assertEqual(given.expected_bucket_owner, "2")
        self.assertEqual((config.region, config.expected_bucket_owner), ("eu-west-1", OWNER))
        self.assertEqual(config.allowed_regions, ("eu-west-1", "us-east-1"))


class CommandTests(AdminCase):
    def setUp(self):
        super().setUp()
        self.repo, self.out = self.root / "repo", self.root / "out"
        write_files(self.repo, {"app.py": "def main():\n    pass\n"})
        publish_design_bundle(self.bundle(), self.folder)
        self.entry = publish_design_bundle(self.child(), self.folder)
        self.page = self.root / "page.css"
        self.page.write_text("a { color: var(--ink); }\n", encoding="utf-8")
        self.use = ("--catalog", self.folder, "--design-ref", CHILD)
        self.commands = (
            (self.repo, "--out", self.out),
            ("export-style", "--out", self.out),
            ("check-style", self.page),
            ("agent", self.repo, "--out", self.out),
        )

    def run_ok(self, *argv):
        status, output, errors = run_cli(*argv)
        self.assertEqual(status, 0, errors)
        return output, errors

    def assert_fails(self, message, *argv):
        with mock.patch("atlas.cli.run_atlas_agent") as agent:
            status, output, errors = run_cli(*argv)
        self.assertEqual((status, output), (1, ""))
        self.assertRegex(errors, f"^atlas: error: .*{message}")
        self.assertFalse(self.out.exists())
        agent.assert_not_called()

    def test_reports_use_the_profile(self):
        self.run_ok(self.repo, "--out", self.out, *self.use)
        self.assertIn("#123456", (self.out / "report.html").read_text(encoding="utf-8"))
        with mock.patch.dict(os.environ, {"ATLAS_CATALOG_SOURCE": str(self.folder)}):
            self.run_ok("export-style", "--out", self.out, "--design-ref", CHILD)
        exported = load_profile(self.out / "profile.json")
        self.assertEqual((exported.name, exported.layout.radius), ("team", 7))
        self.assertIn("profile: team", self.run_ok("check-style", self.page, *self.use)[0])

    def test_agent_uses_the_profile(self):
        result = mock.Mock()
        result.to_dict.return_value = {}
        with mock.patch("atlas.cli.run_atlas_agent", return_value=result) as agent:
            self.run_ok("agent", self.repo, "--out", self.out, "--json", *self.use)
        self.assertEqual(agent.call_args.kwargs["profile"].name, "team")

    def test_digest(self):
        pin = "--expected-design-sha256"
        for command in self.commands:
            self.assert_fails("expected '0", *command, *self.use, pin, "0" * 64)
        self.run_ok("export-style", "--out", self.out, *self.use, pin, self.entry.sha256)

    def test_never_falls_back(self):
        block_catalog_artifact(BASE, self.folder, **REASON)
        source = ("--catalog", self.folder)
        for command in self.commands:
            for options, message in (
                (self.use, "is blocked .WITHDRAWN: Use 2.0.0"),
                ((*source, "--design-ref", "org/none@1.0.0"), "no artifact"),
                ((*source, "--design-ref", "yggdrasil"), "invalid artifact ref"),
                (("--catalog", self.root / "none", "--design-ref", CHILD), "cannot open catalog"),
                (("--design-ref", CHILD), "no catalog given"),
                ((*self.use, "--design", "parchment"), "cannot be used together"),
                (source, "--catalog needs --design-ref"),
                (("--expected-design-sha256", "0" * 64), "needs --design-ref"),
                ((*source, "--design-ref", ""), "--design-ref must not be empty"),
                (("--catalog", "", "--design-ref", CHILD), "--catalog must not be empty"),
                (("--catalog", f"s3://{BUCKET}", "--design-ref", CHILD), "explicit region"),
            ):
                with self.subTest((command[0], message)):
                    self.assert_fails(message, *command, *options)

    def test_deprecated_profiles_give_a_warning(self):
        path = self.folder / "index.json"
        index = json.loads(path.read_bytes())
        index["artifacts"][1]["status"] = "deprecated"
        path.write_text(json.dumps(index), encoding="utf-8")
        errors = self.run_ok("export-style", "--out", self.out, *self.use)[1]
        self.assertIn(f"atlas: warning: {CHILD} is deprecated", errors)

    def test_nothing_changes_without_the_options(self):
        self.run_ok(self.repo, "--out", self.out)
        before = {path.name: path.read_bytes() for path in self.out.iterdir()}
        with (
            mock.patch.dict(os.environ, {"ATLAS_CATALOG_SOURCE": str(self.root / "none")}),
            mock.patch("atlas.cli.create_catalog_resolver", side_effect=AssertionError),
        ):
            self.run_ok(self.repo, "--out", self.out)
            self.assertEqual({p.name: p.read_bytes() for p in self.out.iterdir()}, before)
            self.assertIn("profile: yggdrasil", self.run_ok("check-style", self.page)[0])

    def test_options_can_still_be_shortened(self):
        for option in ("--d", "--des", "--desig", "--design"):
            output, _ = self.run_ok("check-style", self.page, option, "parchment")
            self.assertIn("profile: parchment", output)
        for option in ("--e", "--exp", "--expan"):
            status, _, errors = run_cli(
                self.repo, "--out", self.out, f"{option}=None such", "--expand", "Other"
            )
            self.assertEqual(status, 1)
            self.assertIn("None such", errors)
        self.assertIn("ambiguous", run_cli(self.repo, "--de", "x")[2])
        self.assertNotIn("--desi,", run_cli("--help")[1])

    def test_admin_commands(self):
        target, bundle = self.root / "new", self.bundle()
        digest = validate_design_bundle(bundle)[0].sha256
        output, errors = self.run_ok("catalog", "validate", bundle)
        self.assertEqual((output, errors), (f"{BASE} is valid (sha256: {digest})\n", ""))
        self.assertIn(f"{BASE}, which", self.run_ok("catalog", "validate", self.child())[1])
        output, _ = self.run_ok("catalog", "publish", bundle, "--catalog", target)
        self.assertIn(f"Published {BASE}", output)
        with mock.patch.dict(os.environ, {"ATLAS_CATALOG_SOURCE": str(target)}):
            self.assertEqual(self.run_ok("catalog", "validate", self.child())[1], "")
            self.run_ok("catalog", "publish", self.child())
            output, _ = self.run_ok("catalog", "list")
            self.assertEqual(output, f"{BASE} [active]\n{CHILD} [active, extends {BASE}]\n")
            _, errors = self.run_ok(
                *("catalog", "block", BASE, "--status-code", "OLD", "--status-message", "Bad")
            )
            self.assertIn(f"cannot be used either: {CHILD}", errors)
            self.assertEqual(self.run_ok("catalog", "list")[0], "No design profiles found\n")
            listed = self.run_ok("catalog", "list", "--include-blocked", "--json")[0]
        self.assertEqual([e["status"] for e in json.loads(listed)], ["blocked", "active"])

    def test_admin_commands_fail(self):
        source = ("--catalog", self.folder)
        secret = self.bundle("org/x@1.0.0", files={"note.md": GITHUB_TOKEN})
        secret_name = self.bundle("org/y@1.0.0", files={f"{GITHUB_TOKEN}.txt": "x"})
        for argv, message in (
            (("validate", self.root / "none"), "not a directory"),
            (("validate", secret), "secret"),
            (("publish", secret_name, *source), "secret"),
            (("publish", self.bundle(), *source), "already published"),
            (("publish", self.bundle()), "no catalog given"),
            (("list",), "no catalog given"),
            (
                ("block", "org/x@1.0.0", *source, "--status-code", "A", "--status-message", "B"),
                "no artifact",
            ),
        ):
            with self.subTest(argv[0], message=message):
                self.assert_fails(message, "catalog", *argv)
        self.assertEqual(run_cli("catalog")[0], 2)
        self.assertEqual(run_cli("catalog", "block", BASE)[0], 2)
