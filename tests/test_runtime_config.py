import contextlib
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from atlas.runtime_config import (
    BedrockRuntimeSettings,
    EnvConfigAdapter,
    LocalFileConfigAdapter,
    RuntimeConfig,
    RuntimeConfigError,
    RuntimeModeError,
    RuntimePermissionError,
    ToolPermissions,
    enforce_atlas_runtime,
    load_runtime_config,
)
from tests.helpers import NO_CONFIG_NOTICE, TempDirCase, run_cli, write_files

SECRET = "ghp_" + "a1B2" * 9
MODEL, REGION = "us.anthropic.claude-sonnet-5-6", "us-east-1"
HEAD = 'schema_version = "1.0"\n'
SUBSCRIPTION = HEAD + 'mode = "subscription"\n'
UNREDACTED = SUBSCRIPTION + "[permissions.tools.atlas]\nrequire_secret_redaction = false\n"
BEDROCK = f"""{HEAD}mode = "bedrock"
[bedrock]
aws_profile = "team"
region = "{REGION}"
allowed_regions = ["{REGION}"]
model_id = "{MODEL}"
allowed_models = ["{MODEL}", "other"]
"""


class FileCase(TempDirCase):
    def setUp(self):
        super().setUp()
        self.folder = self.root / "config"
        self.path = self.folder / "runtime.toml"

    def write(self, text):
        write_files(self.folder, {"runtime.toml": text})
        return self.path

    def load(self, text):
        return LocalFileConfigAdapter(config_path=self.write(text)).load()

    def assert_refused(self, message, text=SUBSCRIPTION, error=RuntimeConfigError):
        with self.assertRaisesRegex(error, message) as caught:
            self.load(text)
        self.assertNotIn(SECRET, str(caught.exception))


class LocalFileTests(FileCase):
    def test_all_settings(self):
        config = self.load(
            BEDROCK + '[catalog]\nsource = "s3://designs"\n'
            "[permissions]\nmax_file_reads = 9\ntimeout_seconds = 60\nallow_shell = true\n"
            "[permissions.tools.atlas]\nmax_file_reads = 5\n"
            "[permissions.tools.compass]\nanything = 1\n"
        )
        self.assertEqual(
            config,
            RuntimeConfig(
                "bedrock",
                str(self.path),
                BedrockRuntimeSettings(
                    "bedrock-strands", "team", REGION, (REGION,), MODEL, (MODEL, "other")
                ),
                ToolPermissions(allow_shell=True, max_file_reads=5, timeout_seconds=60),
                "s3://designs",
            ),
        )

    def test_defaults(self):
        self.assertEqual(self.load(SUBSCRIPTION), RuntimeConfig("subscription", str(self.path)))

    def test_settings_of_compass_are_accepted(self):
        config = self.load(
            HEAD + 'mode = "subscription"\ndefault_builder = "a"\ndefault_reviewer = "b"\n'
            '[subscription.profiles.a]\nprovider = "claude"\n'
            '[bedrock]\nprovider = "bedrock"\nagentcore_runtime_arn = "arn:x"\n'
            '[catalog]\nallowed_namespaces = ["org"]\n'
        )
        self.assertEqual(config.mode, "subscription")

    def test_places(self):
        self.write(SUBSCRIPTION)
        for adapter in (
            LocalFileConfigAdapter(self.folder),
            LocalFileConfigAdapter(env={"RUNEWRIGHT_CONFIG_DIR": str(self.folder)}),
        ):
            self.assertEqual(adapter.load().source, str(self.path))
        with mock.patch.dict(os.environ, {"RUNEWRIGHT_CONFIG_DIR": str(self.folder)}):
            self.assertEqual(LocalFileConfigAdapter().path, self.path)
            self.assertEqual(load_runtime_config().mode, "subscription")

    def test_default_place(self):
        with mock.patch.object(Path, "home", return_value=self.root):
            path = LocalFileConfigAdapter(env={"LOCALAPPDATA": str(self.root / "local")}).path
        folder = "local" if os.name == "nt" else ".config"
        self.assertEqual(path, self.root / folder / "runewright" / "runtime.toml")

    def test_without_a_home(self):
        with mock.patch.object(Path, "home", side_effect=RuntimeError):
            self.assertIsNone(load_runtime_config(env={}))

    def test_missing_file(self):
        self.assertIsNone(LocalFileConfigAdapter(self.folder).load())
        with self.assertRaisesRegex(RuntimeConfigError, "no such file"):
            LocalFileConfigAdapter(config_path=self.path).load()

    def test_inside_git(self):
        for name in ("config/.git/HEAD", ".git/HEAD"):
            with self.subTest(name):
                write_files(self.root, {name: ""})
                self.assert_refused("inside of a Git repository")
                (self.root / name).unlink()
                (self.root / name).parent.rmdir()
        for name in ("config/.git", ".git"):  # empty, so not yet a repository for Git
            with self.subTest(name):
                (self.root / name).mkdir()
                self.assert_refused("inside of a Git repository")
                with self.assertRaisesRegex(RuntimeConfigError, "inside of a Git repository"):
                    LocalFileConfigAdapter(config_dir=self.folder).load()
                (self.root / name).rmdir()
        self.assertEqual(self.load(SUBSCRIPTION).mode, "subscription")
        write_files(self.root, {".git": "gitdir: elsewhere"})  # as in a worktree
        self.assert_refused("inside of a Git repository")

    def test_a_repository_in_the_home_directory(self):
        (self.root / ".git").mkdir()
        with mock.patch.object(Path, "home", return_value=self.root):
            self.assertEqual(self.load(SUBSCRIPTION).mode, "subscription")
            (self.folder / ".git").mkdir()  # below it, any counts
            self.assert_refused("inside of a Git repository")
            (self.folder / ".git").rmdir()
            write_files(self.root, {".git/HEAD": ""})
            self.assert_refused("inside of a Git repository")

    def test_a_link_into_git(self):
        write_files(self.root, {"repo/.git/HEAD": ""})
        with mock.patch(
            "atlas.runtime_config.resolve_local", return_value=self.root / "repo" / "runtime.toml"
        ):
            self.assert_refused("inside of a Git repository")

    def test_links(self):
        # Creating links needs privileges on Windows, so they are simulated.
        for method in ("is_symlink", "is_junction"):
            for name in ("runtime.toml", "config"):

                def is_link(path, name=name):
                    return path.name == name

                with self.subTest((method, name)), mock.patch.object(Path, method, is_link):
                    self.assert_refused(f"{name} is a symbolic link or a junction")

    def test_links_further_up(self):
        self.folder = self.root / "linked" / "between" / "config"
        self.path = self.folder / "runtime.toml"
        self.assertEqual(self.load(SUBSCRIPTION).mode, "subscription")
        for method in ("is_symlink", "is_junction"):
            for name in ("linked", "between"):

                def is_link(path, name=name):
                    return path.name == name

                with self.subTest((method, name)), mock.patch.object(Path, method, is_link):
                    self.assert_refused(f"{name} is a symbolic link or a junction")
                    with (
                        contextlib.chdir(self.folder),
                        self.assertRaisesRegex(RuntimeConfigError, f"{name} is a symbolic link"),
                    ):
                        LocalFileConfigAdapter(config_path="runtime.toml").load()

    def test_invalid_files(self):
        for text, message in (
            ("mode = ", "Invalid"),
            ('mode = "bedrock"', "schema_version is None"),
            ('schema_version = "2.0"\nmode = "bedrock"', "schema_version is '2.0'"),
            (HEAD, "no mode"),
            (SUBSCRIPTION + "colour = 1", "top level has unknown keys: 'colour'"),
            (SUBSCRIPTION + "[bedrock]\nmodel = 'x'", "bedrock. has unknown keys: 'model'"),
            (SUBSCRIPTION + "[catalog]\npath = 'x'", "catalog. has unknown keys"),
            (SUBSCRIPTION + "[permissions]\nallow_shel = true", "unknown keys: 'allow_shel'"),
            (SUBSCRIPTION + "[permissions.tools.atlas]\nx = 1", "tools.atlas. has unknown keys"),
            (SUBSCRIPTION + "[permissions]\nallow_shell = 1", "allow_shell must be true or false"),
            (SUBSCRIPTION + "[permissions]\nmax_file_reads = true", "positive integer"),
            (SUBSCRIPTION + "[bedrock]\nallowed_models = 'x'", "must be a list"),
            (SUBSCRIPTION + "[bedrock]\nallowed_models = ['']", "non-empty"),
            (SUBSCRIPTION + "bedrock = 1", "must be a table"),
            (SUBSCRIPTION + "#" * (256 * 1024), "larger than"),
        ):
            with self.subTest(message):
                self.assert_refused(message, text)

    def test_modes(self):
        self.assert_refused("mode api is not enabled", HEAD + 'mode = "api"', RuntimeModeError)
        for mode in ('"free"', "1", "[]"):
            self.assert_refused("unknown mode", f"{HEAD}mode = {mode}", RuntimeModeError)

    def test_secrets(self):
        for text in (
            'api_key = "x"',
            'openaiApiKey = "x"',
            '[bedrock]\naws_secret_access_key = "x"',
            '[subscription.profiles.a]\npassword = "x"',
            '[[permissions.tools.other.list]]\nsession_token = "x"',
        ):
            with self.subTest(text):
                self.assert_refused("must not have the key", SUBSCRIPTION + text)
        for text in (
            f'default_builder = "{SECRET}"',
            f'"{SECRET}" = 1',
            f'[bedrock]\nallowed_models = ["{SECRET}"]',
            f"# {SECRET}",
            f'default_builder = "\\u0067{SECRET[1:]}"',  # escaped, so not in the text as such
        ):
            with self.subTest(text):
                self.assert_refused("contains a secret", SUBSCRIPTION + text)


class EnvironmentTests(FileCase):
    def test_all_settings(self):
        config = EnvConfigAdapter(
            {
                "RUNEWRIGHT_MODE": "bedrock",
                "RUNEWRIGHT_BEDROCK_MODEL": MODEL,
                "RUNEWRIGHT_BEDROCK_ALLOWED_MODELS": f"{MODEL}, other,",
                "RUNEWRIGHT_BEDROCK_REGION": REGION,
                "RUNEWRIGHT_BEDROCK_ALLOWED_REGIONS": REGION,
                "RUNEWRIGHT_AWS_PROFILE": "team",
                "RUNEWRIGHT_PERM_REQUIRE_SECRET_REDACTION": "False",
            }
        ).load()
        self.assertEqual(
            config,
            RuntimeConfig(
                "bedrock",
                "environment",
                BedrockRuntimeSettings(
                    "bedrock-strands", "team", REGION, (REGION,), MODEL, (MODEL, "other")
                ),
                ToolPermissions(require_secret_redaction=False),
            ),
        )

    def test_without_a_mode(self):
        for env in ({}, {"RUNEWRIGHT_MODE": "", "RUNEWRIGHT_BEDROCK_MODEL": MODEL}):
            self.assertIsNone(EnvConfigAdapter(env).load())

    def test_errors(self):
        for name, value, error in (
            ("RUNEWRIGHT_MODE", "api", RuntimeModeError),
            ("RUNEWRIGHT_MODE", "other", RuntimeModeError),
            ("RUNEWRIGHT_PERM_REQUIRE_SECRET_REDACTION", "maybe", RuntimeConfigError),
            ("RUNEWRIGHT_AWS_PROFILE", SECRET, RuntimeConfigError),
        ):
            with self.subTest(name), self.assertRaisesRegex(error, name) as caught:
                EnvConfigAdapter({"RUNEWRIGHT_MODE": "bedrock", name: value}).load()
            self.assertNotIn(SECRET, str(caught.exception))

    def test_order(self):
        env = {"RUNEWRIGHT_MODE": "bedrock", "RUNEWRIGHT_CONFIG_DIR": str(self.folder)}
        path = self.write(SUBSCRIPTION)
        self.assertEqual(load_runtime_config(config_path=path, env=env).mode, "subscription")
        self.assertEqual(load_runtime_config(env=env).mode, "bedrock")
        del env["RUNEWRIGHT_MODE"]
        self.assertEqual(load_runtime_config(env=env).mode, "subscription")
        path.unlink()
        self.assertIsNone(load_runtime_config(env=env))
        with self.assertRaisesRegex(RuntimeConfigError, "no runtime config found"):
            load_runtime_config(env=env, require_config=True)


class EnforceTests(unittest.TestCase):
    def config(self, mode="bedrock", *, permissions=None, **bedrock):
        return RuntimeConfig(
            mode, "test", BedrockRuntimeSettings(**bedrock), permissions or ToolPermissions()
        )

    def test_modes(self):
        for mode, backend in (
            ("subscription", "bedrock-strands"),
            ("subscription", "other"),
            ("bedrock", "claude-cli"),
            ("bedrock", "codex-cli"),
            ("api", "claude-cli"),
            ("api", "bedrock-strands"),
        ):
            with self.subTest((mode, backend)), self.assertRaisesRegex(RuntimeModeError, mode):
                enforce_atlas_runtime(self.config(mode), backend=backend)

    def test_read_only(self):
        wide = ToolPermissions(True, True, require_secret_redaction=False, max_file_reads=20)
        expected = ToolPermissions(require_secret_redaction=False, max_file_reads=20)
        for mode, backend in (
            ("subscription", "claude-cli"),
            ("subscription", "codex-cli"),
            ("bedrock", "bedrock-strands"),
        ):
            config = self.config(mode, permissions=wide, model_id=MODEL, region=REGION)
            self.assertEqual(enforce_atlas_runtime(config, backend=backend), expected)

    def test_redaction(self):
        for backend in ("claude-cli", "codex-cli"):
            with self.assertRaisesRegex(RuntimePermissionError, "without redacting"):
                enforce_atlas_runtime(self.config("subscription"), backend=backend)

    def test_evidence_tools(self):
        denied = ToolPermissions(allow_evidence_tools=False, require_secret_redaction=False)
        for mode, backend in (
            ("subscription", "claude-cli"),
            ("subscription", "codex-cli"),
            ("bedrock", "bedrock-strands"),
        ):
            config = self.config(mode, permissions=denied, model_id=MODEL, region=REGION)
            with (
                self.subTest(backend),
                self.assertRaisesRegex(RuntimePermissionError, "allow_evidence_tools is false"),
            ):
                enforce_atlas_runtime(config, backend=backend)

    def test_allowlists(self):
        lists = {"allowed_models": (MODEL,), "allowed_regions": (REGION,)}
        pinned = {"model_id": MODEL, "region": REGION}
        for settings, model, region, message in (
            (lists, MODEL, REGION, None),
            (pinned, None, None, None),
            (pinned, MODEL, REGION, None),
            (lists, "other", REGION, "model 'other' is not allowed"),
            (lists, MODEL, "eu-west-1", "region 'eu-west-1' is not allowed"),
            (pinned, "other", None, "model 'other' is not allowed"),
            (lists | {"model_id": "other"}, None, REGION, "model 'other' is not allowed"),
            (lists, None, REGION, "no model is given"),
            (lists, MODEL, None, "no region is given"),
            ({}, MODEL, REGION, "needs a model"),
            ({"model_id": MODEL}, MODEL, REGION, "needs a region"),
        ):
            with (
                self.subTest(settings=settings, model=model, region=region),
                self.assertRaisesRegex(RuntimeConfigError, message)
                if message
                else contextlib.nullcontext(),
            ):
                enforce_atlas_runtime(
                    self.config(**settings),
                    backend="bedrock-strands",
                    bedrock_model_id=model,
                    aws_region=region,
                )


class CommandTests(FileCase):
    def setUp(self):
        super().setUp()
        self.repo, self.out = self.root / "repo", self.root / "out"
        write_files(self.repo, {"app.py": "def main():\n    pass\n", ".git/HEAD": ""})
        names = ("ATLAS_BACKEND", "ATLAS_PROFILE", "ATLAS_BEDROCK_MODEL")
        env = {name: "" for name in (*names, "AWS_REGION", "AWS_PROFILE")}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)

    def agent(self, *options, text=None, local=None, folder=None, status=0):
        """The config that the agent is run with, None if it is not, and stderr."""
        folder = folder or self.repo
        if local is not None:
            write_files(folder, {".atlas-agent.json": json.dumps(local)})
        if text is not None:
            options = ("--runtime-config", self.write(text), *options)
        result = mock.Mock()
        result.to_dict.return_value = {}
        with (
            contextlib.chdir(folder),
            mock.patch("atlas.cli.run_atlas_agent", return_value=result) as run,
        ):
            code, _, errors = run_cli("agent", self.repo, "--out", self.out, "--json", *options)
        self.assertEqual(code, status, errors)
        return run.call_args.kwargs["config"] if run.called else None, errors

    def test_reports(self):
        plain = (self.repo, "--out", self.out)
        status, output, errors = run_cli(*plain)
        self.assertEqual((status, errors), (0, NO_CONFIG_NOTICE))
        self.assertNotIn("runtime.toml", output)
        status, _, errors = run_cli(*plain, "--runtime-config", self.write(SUBSCRIPTION))
        self.assertEqual((status, errors), (0, ""))
        for path, message in (
            ("", "must not be empty"),
            (self.root / "none.toml", "no such file"),
            (self.write(HEAD + 'mode = "api"'), "mode api is not enabled"),
        ):
            status, _, errors = run_cli(*plain, "--runtime-config", path)
            self.assertEqual(status, 1)
            self.assertIn(message, errors)

    def test_agent_without_a_config(self):
        config, errors = self.agent(local={"backend": "codex-cli", "max_file_reads": 99})
        self.assertEqual((config.backend, config.max_file_reads, errors), ("codex-cli", 99, ""))

    def test_agent_on_bedrock(self):
        with mock.patch.dict(os.environ, {"AWS_REGION": "eu-west-1", "AWS_PROFILE": "other"}):
            config, errors = self.agent(text=BEDROCK)
        self.assertEqual(
            (config.backend, config.bedrock_model_id, config.aws_region, config.aws_profile),
            ("bedrock-strands", MODEL, REGION, "team"),
        )
        self.assertEqual(errors, "")

    def test_agent_with_a_subscription(self):
        self.assertEqual(self.agent(text=UNREDACTED)[0].backend, "claude-cli")
        config, _ = self.agent("--backend", "codex-cli", "--profile", "login", text=UNREDACTED)
        self.assertEqual((config.backend, config.profile), ("codex-cli", "login"))

    def test_refused_runs(self):
        for text, options, message in (
            (BEDROCK, ("--backend", "claude-cli"), "does not allow the backend"),
            (UNREDACTED, ("--backend", "bedrock-strands"), "does not allow the backend"),
            (SUBSCRIPTION, (), "without redacting"),
            (HEAD + 'mode = "bedrock"', (), "needs a model"),
            (
                BEDROCK + "[permissions]\nallow_evidence_tools = false\n",
                (),
                "allow_evidence_tools is false",
            ),
        ):
            with self.subTest(message):
                config, errors = self.agent(*options, text=text, status=1)
                self.assertIsNone(config)
                self.assertIn(message, errors)

    def test_environment(self):
        with mock.patch.dict(os.environ, {"RUNEWRIGHT_MODE": "subscription"}):
            self.assertIn("without redacting", self.agent(status=1)[1])
        with mock.patch.dict(
            os.environ,
            {"RUNEWRIGHT_MODE": "bedrock", "RUNEWRIGHT_BEDROCK_ALLOWED_MODELS": "a,b"}
            | {"RUNEWRIGHT_BEDROCK_REGION": REGION, "ATLAS_BEDROCK_MODEL": "b"},
        ):
            self.assertEqual(self.agent()[0].bedrock_model_id, "b")
            os.environ["ATLAS_BEDROCK_MODEL"] = "c"
            self.assertIn("'c' is not allowed", self.agent(status=1)[1])

    def test_agent_config_in_git(self):
        local = {
            "backend": "codex-cli",
            "profile": "theirs",
            "aws_profile": "theirs",
            "aws_region": "eu-west-1",
            "bedrock_model_id": "theirs",
            "max_file_reads": 99,
            "timeout_seconds": 10,
        }
        text = BEDROCK.replace('aws_profile = "team"\n', "")
        config, errors = self.agent(text=text, local=local)
        self.assertEqual(
            (config.backend, config.profile, config.aws_profile, config.aws_region),
            ("bedrock-strands", None, None, REGION),
        )
        self.assertEqual(config.bedrock_model_id, MODEL)
        self.assertEqual((config.max_file_reads, config.timeout_seconds), (12, 10))
        self.assertIn(
            "does not let it set: aws_profile, aws_region, backend, bedrock_model_id, profile",
            errors,
        )
        # There is no such setting, so it is a mistake even without a runtime config.
        self.assertIn("mode", self.agent(text=text, local={"mode": "bedrock"}, status=1)[1])

    def test_agent_config_outside_git(self):
        folder = self.root / "own"
        local = {"backend": "codex-cli", "max_file_reads": 99}
        config, errors = self.agent(text=UNREDACTED, local=local, folder=folder)
        self.assertEqual((config.backend, config.max_file_reads, errors), ("codex-cli", 12, ""))
        self.assertIn(
            "does not allow", self.agent(text=BEDROCK, local=local, folder=folder, status=1)[1]
        )

    def test_limits_can_be_raised_by_the_runtime_config(self):
        text = UNREDACTED + "max_file_reads = 30\nmax_repair_rounds = 1\n"
        config, _ = self.agent(text=text)
        self.assertEqual((config.max_file_reads, config.max_repair_rounds), (30, 1))


if __name__ == "__main__":
    unittest.main()
