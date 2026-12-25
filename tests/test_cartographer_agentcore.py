import contextlib
import copy
import io
import json
import logging
import os
import subprocess
import sys
import threading
import time
import tomllib
import types
import unittest
from dataclasses import replace
from unittest import mock

from atlas import catalog as catalog_module
from atlas.cartographer import (
    AgentConfig,
    AgentRunError,
    AtlasToolset,
    InMemoryPublisher,
    run_atlas_agent,
)
from atlas.cartographer.agentcore import (
    AGENTCORE_PROVIDER,
    AGENTCORE_REQUEST_KEYS,
    DEFAULT_DEADLINE_SECONDS,
    DEFAULT_MAX_PAYLOAD_BYTES,
    AgentCoreBackend,
    AgentCoreClientConfig,
    AgentCoreError,
    AgentCoreServerConfig,
    hosted_blueprint_handler,
    validate_agentcore_request,
)
from atlas.catalog import (
    CatalogBlockedError,
    CatalogConfig,
    CatalogError,
    CatalogIntegrityError,
    LocalCatalogResolver,
    S3CatalogResolver,
)
from atlas.project.brief import AtlasBrief
from atlas.runtime_config import (
    BedrockRuntimeSettings,
    RuntimeConfig,
    RuntimeConfigError,
    RuntimeModeError,
    enforce_atlas_runtime,
)
from tests.helpers import ROOT, TempDirCase, run_cli, write_files
from tests.test_cartographer_runner import BROKEN, SECRET, SPEC, RepoCase
from tests.test_catalog import BASE, CHILD, FakeS3, make_catalog

MODEL, REGION = "example.model-1", "us-east-1"
ARN = f"arn:aws:bedrock-agentcore:{REGION}:000000000000:runtime/atlas-example"
SERVER = AgentCoreServerConfig(MODEL, REGION, (MODEL,), (REGION,))
CLIENT = AgentCoreClientConfig(ARN, REGION, (REGION,))
REQUEST = {"schema_version": "1.0", "context": {"areas": []}}
STATIC = {"AWS_ACCESS_KEY_ID": "hidden-id", "AWS_SECRET_ACCESS_KEY": "hidden-value"}


class Runner:
    """Stands in for the model, and keeps its prompts."""

    def __init__(self, *answers):
        self.answers = list(answers or [SPEC])
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, str) else json.dumps(answer)


class FakeRuntime:
    """Stands in for the client of boto3: ``answer`` gets the request and returns the response."""

    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def invoke_agent_runtime(self, **options):
        self.calls.append(options)
        answer = self.answer(json.loads(options["payload"]))
        body = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        return {"statusCode": 200, "response": io.BytesIO(body)}


def hosted(*answers, config=SERVER):
    """A runtime that runs the handler."""
    runner = Runner(*answers)
    runtime = FakeRuntime(
        lambda payload: hosted_blueprint_handler(payload, config, model_runner=runner)
    )
    runtime.runner = runner
    return runtime


def fake_boto3(client, *, method="sso", token="x"):
    boto3 = mock.Mock()
    session = boto3.Session.return_value
    session.client.return_value = client
    session.get_credentials.return_value = mock.Mock(method=method, token=token)
    return boto3


class AwsCase(unittest.TestCase):
    """Without the AWS settings of whoever runs the tests, and with a stand-in for boto3."""

    def setUp(self):
        super().setUp()
        kept = {k: v for k, v in os.environ.items() if not k.upper().startswith("AWS_")}
        patch = mock.patch.dict(os.environ, kept, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def install(self, boto3):
        modules = {
            "boto3": boto3,
            "botocore": types.ModuleType("botocore"),
            "botocore.config": mock.Mock(Config=dict),
        }
        patch = mock.patch.dict(sys.modules, modules)
        patch.start()
        self.addCleanup(patch.stop)


class PackagingTests(unittest.TestCase):
    def test_boto3_is_optional(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(project["dependencies"], [])
        self.assertEqual(
            project["optional-dependencies"]["agentcore"], ["bedrock-agentcore>=0.1", "boto3>=1.34"]
        )
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "sys.modules['boto3'] = sys.modules['bedrock_agentcore'] = None; "
            "import atlas.cartographer.agentcore"
        )
        done = subprocess.run(
            [sys.executable, "-B", "-c", code, str(ROOT / "src")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_constants(self):
        self.assertEqual((AGENTCORE_PROVIDER, DEFAULT_DEADLINE_SECONDS), ("agentcore", 600))
        self.assertEqual((SERVER.deadline_seconds, CLIENT.deadline_seconds), (600, 600))
        self.assertEqual(SERVER.max_payload_bytes, 512 * 1024)


class RequestTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(validate_agentcore_request({**REQUEST, "brief": None}), REQUEST)
        full = {
            **REQUEST,
            "brief": {},
            "previous_spec": SPEC,
            "validation_feedback": {"valid": False},
            "user_feedback": "more",
            "design_ref": CHILD,
            "expected_design_sha256": "a" * 64,
            "trace_id": "t",
            "external_ref": "PR 1",
        }
        self.assertEqual(set(full), AGENTCORE_REQUEST_KEYS)
        result = validate_agentcore_request(full)
        self.assertEqual(result, full)
        self.assertIsNot(result["context"], full["context"])

    def test_refused(self):
        for payload, message in (
            (None, "JSON object"),
            ([], "JSON object"),
            ("{}", "JSON object"),
            *(({**REQUEST, key: "x"}, key) for key in ("repo_path", "model_id", "region")),
            ({**REQUEST, 1: "x"}, "unknown keys"),
            ({"context": {}}, "schema_version is missing"),
            ({"schema_version": "1.0"}, "context is missing"),
            ({**REQUEST, "context": None}, "context is missing"),
            ({**REQUEST, "schema_version": "2.0"}, "schema_version must be"),
            ({**REQUEST, "context": []}, "context"),
            ({**REQUEST, "context": {"x": float("nan")}}, "not valid JSON"),
            ({**REQUEST, "context": {"x": object()}}, "not valid JSON"),
            ({**REQUEST, "context": {"x": "\ud800"}}, "not valid JSON"),
            ({**REQUEST, "brief": "x"}, "brief"),
            ({**REQUEST, "previous_spec": []}, "previous_spec"),
            ({**REQUEST, "validation_feedback": "x"}, "validation_feedback"),
            ({**REQUEST, "user_feedback": {}}, "user_feedback"),
            ({**REQUEST, "trace_id": "a\nb"}, "trace_id"),
            ({**REQUEST, "external_ref": "x" * 201}, "external_ref"),
            ({**REQUEST, "design_ref": "../x"}, "invalid artifact ref"),
            ({**REQUEST, "design_ref": 1}, "invalid artifact ref"),
            ({**REQUEST, "design_ref": CHILD, "expected_design_sha256": "x"}, "64 lowercase"),
            ({**REQUEST, "expected_design_sha256": "a" * 64}, "needs a design_ref"),
        ):
            with self.subTest(message), self.assertRaisesRegex(AgentCoreError, message):
                validate_agentcore_request(payload)

    def test_size(self):
        payload = {**REQUEST, "user_feedback": ""}
        room = DEFAULT_MAX_PAYLOAD_BYTES - len(json.dumps(payload))
        payload["user_feedback"] = "x" * room
        validate_agentcore_request(payload)
        payload["user_feedback"] += "x"
        with self.assertRaisesRegex(AgentCoreError, "more than 524288"):
            validate_agentcore_request(payload)
        # Bytes, not characters.
        with self.assertRaisesRegex(AgentCoreError, "more than 100"):
            validate_agentcore_request(
                {**REQUEST, "user_feedback": "\u20ac" * 20}, max_payload_bytes=100
            )


class HandlerTests(AwsCase, TempDirCase):
    def handle(self, *answers, config=SERVER, **payload):
        self.runner = Runner(*answers)
        return hosted_blueprint_handler({**REQUEST, **payload}, config, model_runner=self.runner)

    def test_result(self):
        result = self.handle(brief={"audience": "executive"}, user_feedback="show the loop")
        self.assertEqual(
            result,
            {
                "blueprint": SPEC,
                "provenance": {"model_id": MODEL, "design_ref": None, "design_sha256": None},
            },
        )
        [prompt] = self.runner.prompts
        self.assertTrue(prompt.startswith("You have no access to the repository"))
        given = json.loads(prompt[prompt.index("Input:\n") + len("Input:\n") :])
        self.assertEqual(given["brief"]["audience"], "executive")
        self.assertEqual(given["user_feedback"], "show the loop")
        self.assertNotIn("[REDACTED]", prompt)

    def test_redacts(self):
        self.handle(
            context={"areas": [SECRET], "api_key": "hunter2-hunter2"},
            previous_spec={"title": SECRET},
            validation_feedback={"errors": [{"message": SECRET}]},
            user_feedback=f"use {SECRET}",
        )
        [prompt] = self.runner.prompts
        self.assertNotIn(SECRET, prompt)
        self.assertNotIn("hunter2", prompt)
        self.assertEqual(prompt.count("[REDACTED]"), 5)

    def test_allowlists(self):
        for changes, message in (
            ({"model_id": "other"}, "model 'other' is not allowed"),
            ({"region": "eu-west-1"}, "region 'eu-west-1' is not allowed"),
            ({"allowed_models": ()}, "list of allowed models"),
            ({"allowed_regions": ()}, "list of allowed regions"),
            ({"allowed_models": f"{MODEL}-x"}, "list of allowed models"),
            ({"deadline_seconds": 0}, "positive number"),
        ):
            with self.subTest(changes), self.assertRaisesRegex(AgentCoreError, message):
                self.handle(config=replace(SERVER, **changes))
            self.assertEqual(self.runner.prompts, [])

    def test_refused_requests(self):
        for payload in ({"repo_path": "."}, {"brief": {"audience": "nobody"}}):
            with self.subTest(payload), self.assertRaisesRegex(AgentCoreError, "invalid request"):
                self.handle(**payload)
            self.assertEqual(self.runner.prompts, [])

    def test_deadline(self):
        silent = threading.Event()
        self.addCleanup(silent.set)
        start = time.monotonic()
        with self.assertRaisesRegex(AgentCoreError, "longer than the 0.05 seconds"):
            hosted_blueprint_handler(
                REQUEST,
                replace(SERVER, deadline_seconds=0.05),
                model_runner=lambda prompt: str(silent.wait(30)),
            )
        self.assertLess(time.monotonic() - start, 10)

    def test_failures(self):
        denied = RuntimeError("prompt was: PRIVATE")
        denied.response = {"Error": {"Code": "AccessDeniedException", "Message": "PRIVATE"}}
        for answer, message in (
            ("PRIVATE prose", "valid JSON"),
            ("[]", "valid JSON"),
            (ValueError("PRIVATE"), "the model failed: ValueError$"),
            (denied, r"RuntimeError \(AccessDeniedException\)$"),
        ):
            with (
                self.subTest(message),
                self.assertRaisesRegex(AgentCoreError, message) as caught,
            ):
                self.handle(answer)
            self.assertNotIn("PRIVATE", str(caught.exception))
        with self.assertRaisesRegex(AgentCoreError, "with text"):
            hosted_blueprint_handler(REQUEST, SERVER, model_runner=lambda prompt: SPEC)

    def test_logs_only_metadata(self):
        logger = logging.getLogger("tests.agentcore")
        payload = {
            **REQUEST,
            "context": {"areas": ["PRIVATE"]},
            "user_feedback": "PRIVATE",
            "trace_id": "trace-1",
            "external_ref": f"PR {SECRET}",
        }
        for answer, outcome in (({"title": "PRIVATE"}, "ok"), (ValueError("PRIVATE"), "failed")):
            with (
                self.subTest(outcome),
                self.assertLogs(logger, "DEBUG") as logs,
                contextlib.suppress(AgentCoreError),
            ):
                hosted_blueprint_handler(
                    payload, SERVER, model_runner=Runner(answer), logger=logger
                )
            [line] = logs.output
            data = json.loads(line[line.index("{") :])
            self.assertGreaterEqual(data.pop("duration_ms"), 0)
            self.assertEqual(
                data,
                {
                    "trace_id": "trace-1",
                    "external_ref": "PR [REDACTED]",
                    "model_id": MODEL,
                    "design_ref": None,
                    "outcome": outcome,
                },
            )

    def test_design(self):
        catalog = make_catalog()
        catalog.write_to(self.root)
        sha256 = catalog.entries[CHILD]["sha256"]
        source = CatalogConfig(str(self.root))
        for config in (
            replace(SERVER, catalog=source),
            replace(SERVER, catalog=LocalCatalogResolver(self.root)),
            replace(SERVER, catalog=source, catalog_allowed_namespaces=("team-a", "org")),
        ):
            for pin in ({}, {"expected_design_sha256": sha256}):
                result = self.handle(config=config, design_ref=CHILD, **pin)
                self.assertEqual(
                    result["provenance"],
                    {"model_id": MODEL, "design_ref": CHILD, "design_sha256": sha256},
                )

    def test_refused_designs(self):
        catalog = make_catalog()
        catalog.write_to(self.root)
        source, resolver = CatalogConfig(str(self.root)), LocalCatalogResolver(self.root)

        def refused(error, message, config, **payload):
            with self.subTest(message, config=config), self.assertRaisesRegex(error, message):
                self.handle(config=config, **{"design_ref": CHILD, **payload})
            self.assertEqual(self.runner.prompts, [])

        refused(AgentCoreError, "no catalog", SERVER)
        for origin in (source, resolver):
            config = replace(SERVER, catalog=origin)
            refused(CatalogIntegrityError, "SHA-256", config, expected_design_sha256="a" * 64)
            refused(CatalogError, "has no artifact", config, design_ref="org/none@1.0.0")
            for allowed in (("org",), ("team-a",)):  # the child itself, and what it extends
                limited = replace(config, catalog_allowed_namespaces=allowed)
                refused(CatalogError, "is not allowed", limited)
            text = replace(config, catalog_allowed_namespaces="team-a org")
            refused(AgentCoreError, "must be a list", text)
        # The list of the server does not widen that of the catalog.
        narrow = replace(source, allowed_namespaces=("org",))
        config = replace(SERVER, catalog=narrow, catalog_allowed_namespaces=("team-a",))
        refused(CatalogError, "is not allowed", config)
        for ref in (BASE, CHILD):
            catalog = make_catalog()
            catalog.update(ref, status="blocked")
            catalog.write_to(self.root)
            for origin in (source, resolver):
                refused(CatalogBlockedError, "is blocked", replace(SERVER, catalog=origin))

    def test_namespaces_come_before_bundles(self):
        catalog = make_catalog()
        catalog.write_to(self.root)
        s3 = FakeS3(catalog)
        source = CatalogConfig(str(self.root))
        for origin in (
            source,
            LocalCatalogResolver(self.root),
            LocalCatalogResolver(self.root, allowed_namespaces=("team-a", "org")),
            S3CatalogResolver("example-catalog", client=s3),
        ):
            for allowed, read in (
                (("org",), []),  # not the design itself
                (("team-a",), ["index.json"]),  # not the one that it extends
            ):
                s3.calls.clear()
                config = replace(SERVER, catalog=origin, catalog_allowed_namespaces=allowed)
                with (
                    self.subTest(origin, allowed=allowed),
                    mock.patch("atlas.catalog._read_file", wraps=catalog_module._read_file) as file,
                ):
                    with self.assertRaisesRegex(CatalogError, "is not allowed"):
                        self.handle(config=config, design_ref=CHILD)
                    names = [call.args[1] for call in file.call_args_list]
                    names += [request["Key"] for request in s3.calls]
                    self.assertEqual(names, read)
        # Nor does the list of the server widen that of a resolver.
        narrow = LocalCatalogResolver(self.root, allowed_namespaces=("team-a",))
        config = replace(SERVER, catalog=narrow, catalog_allowed_namespaces=("team-a", "org"))
        with self.assertRaisesRegex(CatalogError, "is not allowed"):
            self.handle(config=config, design_ref=CHILD)

    def test_converse(self):
        client = mock.Mock()
        content = [{"reasoningContent": {}}, {"text": json.dumps(SPEC)}]
        response = {"stopReason": "end_turn", "output": {"message": {"content": content}}}
        client.converse.return_value = response
        boto3 = fake_boto3(client)
        self.install(boto3)
        self.assertEqual(hosted_blueprint_handler(REQUEST, SERVER)["blueprint"], SPEC)
        call = boto3.Session.return_value.client.call_args
        self.assertEqual((call.args, call.kwargs["region_name"]), (("bedrock-runtime",), REGION))
        options = call.kwargs["config"]
        self.assertTrue(options["ignore_configured_endpoint_urls"])
        self.assertLessEqual(options["read_timeout"], 600)
        self.assertEqual(client.converse.call_args.kwargs["modelId"], MODEL)
        response["stopReason"] = "max_tokens"
        with self.assertRaisesRegex(AgentCoreError, "cut off"):
            hosted_blueprint_handler(REQUEST, SERVER)
        with (
            mock.patch.dict(os.environ, STATIC),
            self.assertRaisesRegex(AgentCoreError, "static AWS access keys"),
        ):
            hosted_blueprint_handler(REQUEST, SERVER)


class BackendTests(AwsCase, RepoCase):
    def generate(self, client=None, config=CLIENT, *, env=None, brief=None, **options):
        backend = AgentCoreBackend(config, client=client, env={} if env is None else env)
        return backend.generate_blueprint(
            options.pop("context", {"areas": []}),
            toolset=AtlasToolset(self.repo),
            brief=brief or AtlasBrief(),
            **options,
        )

    def test_request(self):
        runtime = hosted()
        design = str(self.root / "own.json")
        self.assertEqual(self.generate(runtime, brief=AtlasBrief(design=design)), SPEC)
        [call] = runtime.calls
        payload = json.loads(call.pop("payload"))
        self.assertEqual(
            call,
            {
                "agentRuntimeArn": ARN,
                "contentType": "application/json",
                "accept": "application/json",
            },
        )
        self.assertEqual(set(payload), {"schema_version", "context", "brief", "trace_id"})
        self.assertNotIn("design", payload["brief"])

    def test_redacts(self):
        runtime = hosted()
        self.generate(
            runtime,
            context={"areas": [SECRET]},
            previous_spec={"title": SECRET},
            validation_feedback={"errors": [SECRET]},
            user_feedback=SECRET,
        )
        sent = runtime.calls[0]["payload"].decode()
        self.assertNotIn(SECRET, sent)
        self.assertEqual(sent.count("[REDACTED]"), 4)

    def test_redacts_what_only_a_key_tells_of(self):
        secrets = {
            "api_key": "hunter2-hunter2",
            "DB_PASSWORD": 'hunter2 "quoted" \\ \u20ac',
            "client_secret": "hunter2'hunter2",
            "aws_secret_access_key": "hunter2/" * 5,
            "token": "hunter2-hunter2",
        }
        plain = {"token": "identifier", "secret": "${SECRET}", "title": "hunter", "count": 1}
        given = {"areas": [{"settings": secrets}, plain]}
        runtime = hosted()
        self.generate(
            runtime, context=given, previous_spec=given, validation_feedback={"errors": [given]}
        )
        sent = runtime.calls[0]["payload"].decode()
        self.assertNotIn("hunter2", sent)
        payload = json.loads(sent)
        clean = {"areas": [{"settings": dict.fromkeys(secrets, "[REDACTED]")}, plain]}
        self.assertEqual(payload["context"], clean)
        self.assertEqual(payload["previous_spec"], clean)
        self.assertEqual(payload["validation_feedback"], {"errors": [clean]})
        self.assertEqual(given["areas"][0]["settings"], secrets)  # not changed in place

    def test_static_keys(self):
        runtime = hosted()
        for env, message in (
            (STATIC, "static AWS access keys"),
            ({"aws_access_key_id": "hidden-id"}, "static AWS access keys"),
            (
                {**STATIC, "AWS_ACCESS_KEY_ID": "AKIA" + "X" * 16, "AWS_SESSION_TOKEN": "x"},
                "static AWS access keys",
            ),
            ({"AWS_BEARER_TOKEN_BEDROCK": "hidden-value"}, "AWS_BEARER_TOKEN_BEDROCK"),
            ({"AWS_BEARER_TOKEN_OTHER": "hidden-value"}, "AWS_BEARER_TOKEN_OTHER"),
        ):
            with self.subTest(env), self.assertRaisesRegex(AgentCoreError, message) as caught:
                self.generate(runtime, env=env)
            self.assertIsInstance(caught.exception, AgentRunError)
            self.assertNotIn("hidden", str(caught.exception))
        with (
            mock.patch.dict(os.environ, STATIC),
            self.assertRaisesRegex(AgentCoreError, "static AWS access keys"),
        ):
            AgentCoreBackend(CLIENT, client=runtime).generate_blueprint(
                {}, toolset=AtlasToolset(self.repo), brief=AtlasBrief()
            )
        self.assertEqual(runtime.calls, [])
        self.assertEqual(self.generate(runtime, env={**STATIC, "AWS_SESSION_TOKEN": "x"}), SPEC)

    def test_client(self):
        boto3 = fake_boto3(hosted())
        self.install(boto3)
        self.generate(config=replace(CLIENT, aws_profile="team", deadline_seconds=7))
        boto3.Session.assert_called_once_with(profile_name="team", region_name=REGION)
        boto3.Session.return_value.client.assert_called_once_with(
            "bedrock-agentcore",
            region_name=REGION,
            config={
                "read_timeout": 7,
                "connect_timeout": 7,
                "retries": {"total_max_attempts": 2},
                "ignore_configured_endpoint_urls": True,
            },
        )

    def test_unusable_clients(self):
        self.install(fake_boto3(hosted(), method="shared-credentials-file", token=None))
        with self.assertRaisesRegex(AgentRunError, "profile holds static access keys"):
            self.generate()
        boto3 = fake_boto3(hosted())
        boto3.Session.return_value.get_credentials.return_value = None
        self.install(boto3)
        with self.assertRaisesRegex(AgentRunError, "no AWS credentials"):
            self.generate()
        boto3.Session.side_effect = OSError(f"no profile {SECRET}")
        with self.assertRaisesRegex(AgentRunError, "OSError: no profile") as caught:
            self.generate()
        self.assertNotIn(SECRET, str(caught.exception))
        self.install(None)
        with self.assertRaisesRegex(AgentRunError, r"pip install '\.\[agentcore\]'"):
            self.generate()

    def test_settings(self):
        for changes, message in (
            ({"runtime_arn": ""}, "runtime ARN"),
            ({"runtime_arn": ARN.replace("bedrock-agentcore", "lambda")}, "runtime ARN"),
            ({"runtime_arn": ARN.replace(REGION, "eu-west-1")}, "in the region 'eu-west-1'"),
            ({"region": "eu-west-1"}, "not allowed"),
            ({"region": ""}, "not allowed"),
            ({"allowed_regions": ()}, "list of allowed regions"),
            ({"deadline_seconds": -1}, "positive number"),
            ({"design_ref": "x"}, "invalid artifact ref"),
            ({"expected_design_sha256": "a" * 64}, "needs a design_ref"),
        ):
            with self.subTest(changes), self.assertRaisesRegex(AgentCoreError, message):
                AgentCoreBackend(replace(CLIENT, **changes))

    def test_refused_answers(self):
        origin = {"model_id": MODEL, "design_ref": None, "design_sha256": None}
        pinned = replace(CLIENT, design_ref=CHILD, expected_design_sha256="a" * 64)
        design = {**origin, "design_ref": CHILD}
        for config, answer, message in (
            (CLIENT, b"no", "not valid JSON"),
            (CLIENT, b"\xff", "Unicode"),
            (CLIENT, b'{"blueprint": NaN}', "not valid JSON"),
            (CLIENT, [], "JSON object"),
            (CLIENT, {"provenance": origin}, "blueprint"),
            (CLIENT, {"blueprint": {}, "provenance": origin}, "empty"),
            (CLIENT, {"blueprint": SPEC}, "provenance"),
            (CLIENT, {"blueprint": SPEC, "provenance": {}}, "model_id"),
            (CLIENT, {"blueprint": SPEC, "provenance": design}, "another design_ref"),
            (
                CLIENT,
                {"blueprint": SPEC, "provenance": {**origin, "design_sha256": "a" * 64}},
                "without a design_ref",
            ),
            (pinned, {"blueprint": SPEC, "provenance": origin}, "another design_ref"),
            (pinned, {"blueprint": SPEC, "provenance": design}, "no valid design_sha256"),
            (
                pinned,
                {"blueprint": SPEC, "provenance": {**design, "design_sha256": "b" * 64}},
                "another design_sha256",
            ),
        ):
            with self.subTest(message), self.assertRaisesRegex(AgentRunError, message):
                self.generate(FakeRuntime(lambda payload, answer=answer: answer), config)
        with (
            mock.patch("atlas.cartographer.agentcore._MAX_RESPONSE_BYTES", 10),
            self.assertRaisesRegex(AgentRunError, "more than 10 bytes"),
        ):
            self.generate(hosted())

    def test_design(self):
        catalog = make_catalog()
        catalog.write_to(self.root / "catalog")
        server = replace(SERVER, catalog=CatalogConfig(str(self.root / "catalog")))
        sha256 = catalog.entries[CHILD]["sha256"]
        client = replace(CLIENT, design_ref=CHILD, expected_design_sha256=sha256)
        self.assertEqual(self.generate(hosted(config=server), client), SPEC)

    def test_failures(self):
        def fail(payload):
            raise RuntimeError(f"denied {SECRET} for {ARN}")

        with self.assertRaisesRegex(AgentRunError, "RuntimeError: denied") as caught:
            self.generate(FakeRuntime(fail))
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertNotIn("000000000000", str(caught.exception))
        client = mock.Mock()
        client.invoke_agent_runtime.return_value = {"statusCode": 500}
        with self.assertRaisesRegex(AgentRunError, "status 500"):
            self.generate(client)

    def test_deadline(self):
        silent = threading.Event()
        self.addCleanup(silent.set)
        with self.assertRaisesRegex(AgentRunError, "longer than 0.05 seconds"):
            self.generate(
                FakeRuntime(lambda payload: silent.wait(30)), replace(CLIENT, deadline_seconds=0.05)
            )

    def test_run(self):
        runtime = hosted(BROKEN, SPEC)
        before = self.files()
        result = run_atlas_agent(
            self.repo,
            config=AgentConfig("agentcore"),
            backend=AgentCoreBackend(CLIENT, client=runtime, env={}),
            publisher=InMemoryPublisher(),
        )
        self.assertEqual((result.backend, result.validation_rounds), ("agentcore", 2))
        self.assertIn("was refused", runtime.runner.prompts[1])
        self.assertNotIn(str(self.repo), "".join(runtime.runner.prompts))
        self.assertEqual(self.files(), before)

    def test_keeps_an_earlier_blueprint_if_the_runtime_fails(self):
        warned = copy.deepcopy(SPEC)
        warned["edges"][0]["label"] = "A LABEL THAT IS TOO LONG"
        backend = AgentCoreBackend(CLIENT, client=hosted(warned, RuntimeError("throttled")), env={})
        result = run_atlas_agent(self.repo, config=AgentConfig("agentcore"), backend=backend)
        self.assertTrue(any("kept the blueprint" in text for text in result.summary["notices"]))

    def test_run_of_the_config(self):
        runtime = hosted()
        boto3 = fake_boto3(runtime)
        self.install(boto3)
        config = AgentConfig(
            "agentcore",
            aws_region=REGION,
            aws_profile="team",
            timeout_seconds=30,
            agentcore_runtime_arn=ARN,
            agentcore_allowed_regions=f"{REGION}, eu-west-1",
        )
        self.assertEqual(run_atlas_agent(self.repo, config=config).backend, "agentcore")
        boto3.Session.assert_called_once_with(profile_name="team", region_name=REGION)
        self.assertEqual(runtime.calls[0]["agentRuntimeArn"], ARN)
        with self.assertRaisesRegex(AgentCoreError, "list of allowed regions"):
            run_atlas_agent(self.repo, config=replace(config, agentcore_allowed_regions=()))


class ConfigTests(TempDirCase):
    def test_agent_config(self):
        config = AgentConfig("agentcore", agentcore_allowed_regions=[REGION, "eu-west-1"])
        self.assertEqual(config.agentcore_allowed_regions, (REGION, "eu-west-1"))
        self.assertEqual(AgentConfig.from_dict(json.loads(json.dumps(config.to_dict()))), config)
        for value in (None, 1, [1], [""]):
            with self.subTest(value), self.assertRaisesRegex(ValueError, "allowed_regions"):
                AgentConfig(agentcore_allowed_regions=value)
        with self.assertRaisesRegex(ValueError, "contains a secret") as caught:
            AgentConfig(agentcore_allowed_regions=[SECRET])
        self.assertNotIn(SECRET, str(caught.exception))

    def test_enforcement(self):
        settings = BedrockRuntimeSettings(region=REGION, model_id=MODEL)
        enforce_atlas_runtime(RuntimeConfig("bedrock", "test", settings), backend="agentcore")
        with self.assertRaisesRegex(RuntimeModeError, "does not allow the backend"):
            enforce_atlas_runtime(RuntimeConfig("subscription", "test"), backend="agentcore")
        with self.assertRaisesRegex(RuntimeConfigError, "region 'x' is not allowed"):
            enforce_atlas_runtime(
                RuntimeConfig("bedrock", "test", settings), backend="agentcore", aws_region="x"
            )

    def agent(self, *options, env=None, runtime=None, status=0):
        """The config that the agent is run with, None if it is not, and stderr."""
        repo = self.root / "repo"
        write_files(repo, {"app.py": "def main():\n    pass\n"})
        if runtime is not None:
            write_files(self.root / "config", {"runtime.toml": runtime})
            options = (*options, "--runtime-config", self.root / "config" / "runtime.toml")
        kept = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith(("AWS_", "ATLAS_", "RUNEWRIGHT_MODE"))
        }
        result = mock.Mock()
        result.to_dict.return_value = {}
        with (
            contextlib.chdir(repo),
            mock.patch.dict(os.environ, kept | (env or {}), clear=True),
            mock.patch("atlas.cli.run_atlas_agent", return_value=result) as run,
        ):
            code, _, errors = run_cli("agent", repo, "--json", *options)
        self.assertEqual(code, status, errors)
        return run.call_args.kwargs["config"] if run.called else None, errors

    def test_options(self):
        expected = AgentConfig(
            "agentcore",
            agentcore_runtime_arn=ARN,
            agentcore_region=REGION,
            agentcore_allowed_regions=(REGION, "eu-west-1"),
        )
        values = (ARN, REGION, f"{REGION},eu-west-1")
        names = ("runtime-arn", "region", "allowed-regions")
        options = [
            part
            for name, value in zip(names, values, strict=True)
            for part in (f"--agentcore-{name}", value)
        ]
        self.assertEqual(self.agent("--backend", "agentcore", *options)[0], expected)
        env = {
            f"ATLAS_AGENTCORE_{name.upper().replace('-', '_')}": value
            for name, value in zip(names, values, strict=True)
        }
        self.assertEqual(self.agent(env=env | {"ATLAS_BACKEND": "agentcore"})[0], expected)
        for name in names:
            config, errors = self.agent(f"--agentcore-{name}", "", status=1)
            self.assertIsNone(config)
            self.assertIn(f"--agentcore-{name} must not be empty", errors)

    def test_audience_can_still_be_shortened(self):
        self.agent("--a", "executive")
        self.agent("--aud", "executive")

    def test_runtime_config(self):
        runtime = (
            f'schema_version = "1.0"\nmode = "bedrock"\n[bedrock]\nregion = "{REGION}"\n'
            f'model_id = "{MODEL}"\n'
        )
        options = ("--backend", "agentcore", "--agentcore-runtime-arn", ARN)
        config, _ = self.agent(*options, runtime=runtime)
        self.assertEqual(
            (config.backend, config.aws_region, config.agentcore_allowed_regions),
            ("agentcore", REGION, (REGION,)),
        )
        for more, text, message in (
            (("--agentcore-region", "eu-west-1"), runtime, "region 'eu-west-1' is not allowed"),
            ((), 'schema_version = "1.0"\nmode = "subscription"\n', "does not allow the backend"),
        ):
            config, errors = self.agent(*options, *more, runtime=text, status=1)
            self.assertIsNone(config)
            self.assertIn(message, errors)


del AwsCase, RepoCase  # not to be run on their own


if __name__ == "__main__":
    unittest.main()
