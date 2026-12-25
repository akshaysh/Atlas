import base64
import copy
import json
import subprocess
import sys
import threading
import time
import tomllib
import types
import unittest
from pathlib import Path
from unittest import mock

from atlas.cartographer import (
    AgentConfig,
    AgentRunError,
    AtlasToolset,
    run_atlas_agent,
)
from atlas.cartographer.strands_backend import StrandsBedrockBackend, agentcore_handler
from atlas.project.brief import AtlasBrief
from tests.helpers import ROOT
from tests.test_cartographer_runner import (
    BROKEN,
    REPORTS,
    SECRET,
    SILENT,
    SPEC,
    SVG_NAMES,
    WRITTEN,
    RepoCase,
    ScriptedBackend,
)


class FakeStrands:
    """Stands in for ``strands`` and ``boto3``, and keeps how they were used.

    ``answer`` is the text of the agent, or is called with the agent to get it.
    """

    def __init__(self, answer):
        self.answer = answer
        self.models, self.agents, self.profiles = [], [], []
        fake = self

        class BedrockModel:
            def __init__(self, **options):
                if options.get("region_name") and options.get("boto_session"):
                    raise ValueError("Cannot specify both")  # as the real one
                fake.models.append(options)

        class Agent:
            def __init__(self, *, model, tools, system_prompt, callback_handler):
                self.model, self.system_prompt = model, system_prompt
                self.tools = {function.__name__: function for function in tools}
                self.callback_handler = callback_handler
                fake.agents.append(self)

            def __call__(self, prompt):
                self.prompt = prompt
                self.callback_handler(data="...")
                return fake.answer(self) if callable(fake.answer) else fake.answer

        def tool(function):
            function.is_tool = True
            return function

        def session(**options):
            fake.profiles.append(options)
            return "session"

        strands, models = types.ModuleType("strands"), types.ModuleType("strands.models")
        boto3, config = types.ModuleType("boto3"), types.ModuleType("botocore.config")
        config.Config = dict
        strands.Agent, strands.tool, strands.models = Agent, tool, models
        models.BedrockModel = BedrockModel
        boto3.Session = session
        self.modules = {
            "strands": strands,
            "strands.models": models,
            "boto3": boto3,
            "botocore": types.ModuleType("botocore"),
            "botocore.config": config,
        }


class StrandsCase(RepoCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch("atlas.cartographer.strands_backend.os.environ", {})
        patch.start()
        self.addCleanup(patch.stop)

    def install(self, answer):
        fake = FakeStrands(answer)
        patch = mock.patch.dict(sys.modules, fake.modules)
        patch.start()
        self.addCleanup(patch.stop)
        return fake

    def uninstall(self):
        patch = mock.patch.dict(sys.modules, {"strands": None, "strands.models": None})
        patch.start()
        self.addCleanup(patch.stop)

    def generate(self, config=None, **options):
        return StrandsBedrockBackend(config or AgentConfig("bedrock-strands")).generate_blueprint(
            {"areas": []},
            toolset=AtlasToolset(self.repo, max_file_reads=1),
            brief=AtlasBrief(),
            **options,
        )


class PackagingTests(unittest.TestCase):
    def test_strands_is_optional(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(project["dependencies"], [])
        self.assertEqual(project["optional-dependencies"]["strands"], ["strands-agents>=0.1"])

    def test_import_does_not_load_strands(self):
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "sys.modules['strands'] = sys.modules['boto3'] = None; "
            "import atlas, atlas.cartographer.strands_backend"
        )
        done = subprocess.run(
            [sys.executable, "-B", "-c", code, str(ROOT / "src")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""))


class BackendTests(StrandsCase):
    def test_missing_strands(self):
        self.uninstall()
        for run in (
            self.generate,
            lambda: run_atlas_agent(self.repo, config=AgentConfig("bedrock-strands")),
            lambda: agentcore_handler({"repo_path": str(self.repo)}),
        ):
            with self.assertRaises(AgentRunError) as caught:
                run()
            self.assertIn("pip install '.[strands]'", str(caught.exception))

    def test_model(self):
        fake = self.install("{}")
        self.generate(AgentConfig("bedrock-strands", bedrock_model_id="m", aws_region="r"))
        self.generate(AgentConfig("bedrock-strands", bedrock_model_id="m"))
        self.assertEqual(fake.profiles, [])
        self.generate(
            AgentConfig("bedrock-strands", bedrock_model_id="m", aws_region="r", aws_profile="p")
        )
        clients = [options.pop("boto_client_config") for options in fake.models]
        self.assertEqual(
            fake.models,
            [
                {"model_id": "m", "region_name": "r"},
                {"model_id": "m", "region_name": None},
                {"model_id": "m", "boto_session": "session"},
            ],
        )
        self.assertEqual(fake.profiles, [{"profile_name": "p", "region_name": "r"}])
        self.assertEqual(
            clients,
            [{"read_timeout": 120, "connect_timeout": 10, "retries": {"total_max_attempts": 2}}]
            * 3,
        )
        self.generate(AgentConfig("bedrock-strands", timeout_seconds=7))
        client = fake.models[-1]["boto_client_config"]
        self.assertEqual((client["read_timeout"], client["connect_timeout"]), (7, 7))

    def test_refuses_a_bedrock_key(self):
        fake = self.install("{}")
        with (
            mock.patch(
                "atlas.cartographer.strands_backend.os.environ",
                {"AWS_BEARER_TOKEN_BEDROCK": "hidden-value"},
            ),
            self.assertRaisesRegex(AgentRunError, "AWS_BEARER_TOKEN_BEDROCK") as caught,
        ):
            self.generate()
        self.assertNotIn("hidden-value", str(caught.exception))
        self.assertEqual(fake.agents, [])

    def test_tools(self):
        fake = self.install("{}")
        self.generate()
        tools = fake.agents[0].tools
        self.assertEqual(set(tools), {"get_context", "read_repo_file", "validate_arch"})
        for function in tools.values():
            self.assertTrue(function.is_tool)
            self.assertTrue(function.__doc__)
        toolset = AtlasToolset(self.repo)
        self.assertEqual(json.loads(tools["get_context"]()), toolset.get_context())
        with self.assertRaisesRegex(ValueError, "must not contain"):
            tools["read_repo_file"]("../x")
        self.assertEqual(
            json.loads(tools["read_repo_file"]("shop/db/disk.py")),
            toolset.read_repo_file("shop/db/disk.py"),
        )
        with self.assertRaisesRegex(ValueError, "used up"):
            tools["read_repo_file"]("shop/db/disk.py")
        self.assertTrue(json.loads(tools["validate_arch"](SPEC))["valid"])
        self.assertFalse(json.loads(tools["validate_arch"](BROKEN))["valid"])
        [issue] = json.loads(tools["validate_arch"](SILENT))["errors"]
        self.assertEqual(issue["rule"], "undeclared-omissions")

    def test_prompt(self):
        fake = self.install("{}")
        self.generate(previous_spec=SPEC, user_feedback="show the loop")
        prompt = fake.agents[0].prompt
        given = json.loads(prompt[prompt.index("Input:\n") + len("Input:\n") :])
        self.assertEqual(given["user_feedback"], "show the loop")
        self.assertEqual(given["previous_spec"], SPEC)

    def test_answers(self):
        text = json.dumps(SPEC, indent=2)
        for answer in (text, f"\n{text}\n", f"```json\n{text}\n```\n", f"```\n{text}\n```"):
            with self.subTest(answer[:9]):
                self.install(answer)
                self.assertEqual(self.generate(), SPEC)
        for answer in (
            "",
            "no",
            "[]",
            text[:-9],
            f"Here it is:\n{text}",
            f"{text}\n{text}",
            f"```json\n[{text}]\n```",
            f"```\n{text}\n```\n```\n{text}\n```",
            '{"nodes": NaN}',
            "[" * 100_000,
        ):
            with self.subTest(answer[:12]):
                self.install(answer)
                with self.assertRaisesRegex(AgentRunError, "valid JSON"):
                    self.generate()

    def test_failures(self):
        def fail(agent):
            raise RuntimeError(f"denied {SECRET}")

        self.install(fail)
        with self.assertRaisesRegex(AgentRunError, "RuntimeError: denied") as caught:
            self.generate()
        self.assertNotIn(SECRET, str(caught.exception))

    def test_timeout(self):
        self.install("{}")
        with (
            mock.patch("atlas.cartographer.strands_backend.time.monotonic", side_effect=[0, 8]),
            self.assertRaisesRegex(AgentRunError, "longer than 7 seconds"),
        ):
            self.generate(AgentConfig("bedrock-strands", timeout_seconds=7))

    def test_timeout_without_events(self):
        silent = threading.Event()
        self.addCleanup(silent.set)
        self.install(lambda agent: str(silent.wait(30)))
        start = time.monotonic()
        with self.assertRaisesRegex(AgentRunError, "longer than 1 seconds"):
            self.generate(AgentConfig("bedrock-strands", timeout_seconds=1))
        self.assertLess(time.monotonic() - start, 10)

    def test_run_of_the_config(self):
        answers = [BROKEN, SPEC]
        fake = self.install(lambda agent: json.dumps(answers.pop(0)))
        result = run_atlas_agent(self.repo, config=AgentConfig("bedrock-strands"))
        self.assertEqual((result.backend, result.validation_rounds), ("bedrock-strands", 2))
        self.assertIn("was refused", fake.agents[1].prompt)


class HandlerTests(StrandsCase):
    def handle(self, *answers, **payload):
        self.backend = ScriptedBackend(*answers)
        result = agentcore_handler({"repo_path": str(self.repo), **payload}, backend=self.backend)
        return json.loads(json.dumps(result))  # as it is sent

    def test_run(self):
        before = self.files()
        result = self.handle(SPEC)
        self.assertEqual(
            set(result), {"session_id", "rev_id", "valid", "session_state", "summary", "artifacts"}
        )
        self.assertEqual((result["rev_id"], result["valid"]), ("rev-1", True))
        self.assertEqual(result["session_state"]["session_id"], result["session_id"])
        self.assertEqual(result["summary"]["project"], "shop")
        self.assertEqual(set(result["artifacts"]), REPORTS)
        self.assertEqual({item["encoding"] for item in result["artifacts"].values()}, {"utf-8"})
        self.assertEqual(json.loads(result["artifacts"]["atlas-arch.json"]["content"]), WRITTEN)
        self.assertEqual(result["summary"]["omitted"], 2)
        self.assertEqual(self.files(), before)

    def test_runs_on_bedrock(self):
        fake = self.install(json.dumps(SPEC))
        result = agentcore_handler(
            {"repo_path": str(self.repo), "aws_region": "r", "bedrock_model_id": "m", "brief": None}
        )
        self.assertTrue(result["valid"])
        self.assertLessEqual({"model_id": "m", "region_name": "r"}.items(), fake.models[0].items())

    def test_continues_a_session(self):
        changed = copy.deepcopy(SPEC)
        changed["nodes"][2]["title"] = "Ledger"
        first = self.handle(SPEC, brief={"audience": "executive"})
        second = self.handle(changed, session_state=first["session_state"], feedback="rename it")
        [call] = self.backend.calls
        self.assertEqual(call["previous_spec"], WRITTEN)
        self.assertEqual(call["user_feedback"], "rename it")
        self.assertEqual(call["brief"].audience, "executive")
        self.assertEqual((second["session_id"], second["rev_id"]), (first["session_id"], "rev-2"))
        # A session without its blueprint, such as one of the command line, is fine too.
        del second["session_state"]["blueprint"]
        self.assertEqual(
            self.handle(SPEC, session_state=second["session_state"])["rev_id"], "rev-3"
        )
        self.assertIsNone(self.backend.calls[0]["previous_spec"])

    def test_figures(self):
        png = b"\x89PNG\r\n\x1a\n"

        def export(*args, formats, **options):
            return {"architecture.svg": b"<svg/>", "flowchart.svg": b"<svg/>"} | (
                {"architecture.png": png} if "png" in formats else {}
            )

        with (
            mock.patch("atlas.output.export.find_headless_browser", return_value=Path("edge")),
            mock.patch("atlas.output.export.export_static_artifacts", side_effect=export),
        ):
            artifacts = self.handle(SPEC, brief={"target": "slides"})["artifacts"]
        for name in SVG_NAMES:
            self.assertEqual(artifacts[name], {"encoding": "utf-8", "content": "<svg/>"})
        self.assertEqual(artifacts["architecture.png"]["encoding"], "base64")
        self.assertEqual(base64.b64decode(artifacts["architecture.png"]["content"]), png)

    def test_design(self):
        (self.repo / "own.json").write_text('{"name": "own"}', encoding="utf-8")
        result = self.handle(SPEC, brief={"audience": "maintainer"}, design="own.json")
        self.assertEqual(result["summary"]["brief"]["design"], "own.json")
        self.assertEqual(result["summary"]["brief"]["audience"], "maintainer")
        outside = self.root / "outside.json"
        outside.write_text('{"name": "outside"}', encoding="utf-8")
        for payload in (
            {"design": "../outside.json"},
            {"design": str(outside)},
            {"brief": {"design": str(outside)}},
        ):
            with self.subTest(payload), self.assertRaisesRegex(ValueError, "refused"):
                self.handle(SPEC, **payload)
            self.assertEqual(self.backend.calls, [])

    def test_invalid_payloads(self):
        for payload, message in (
            ({"repo_path": None}, "repo_path"),
            ({"repo_path": 1}, "repo_path"),
            ({"repo_path": str(self.root / "none")}, "not a directory"),
            ({"api_key": "x"}, "unknown keys"),
            ({"feedback": 1}, "feedback"),
            ({"brief": "x"}, "brief"),
            ({"design": 1}, "design"),
            ({"aws_region": 1}, "aws_region"),
            ({"session_state": []}, "session_state"),
            ({"session_state": {}}, "invalid session_state"),
            ({"session_state": {"blueprint": {}}}, "must be a string"),
        ):
            with self.subTest(payload), self.assertRaisesRegex(ValueError, message):
                self.handle(SPEC, **payload)
            self.assertEqual(self.backend.calls, [])
        with self.assertRaisesRegex(ValueError, "JSON object"):
            agentcore_handler([])


del RepoCase, StrandsCase  # not to be run on their own


if __name__ == "__main__":
    unittest.main()
