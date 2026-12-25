import http.client
import json
import re
import socket
import threading
import unittest
from dataclasses import replace
from unittest import mock

from atlas import agentcore_http
from atlas.agentcore_http import config_from_env, create_server
from atlas.cartographer.agentcore import AgentCoreError
from atlas.catalog import (
    CatalogBlockedError,
    CatalogConfig,
    CatalogError,
    CatalogIntegrityError,
    CatalogNotFoundError,
)
from tests.helpers import ROOT, TempDirCase
from tests.test_cartographer_agentcore import MODEL, REGION, REQUEST, SERVER, Runner
from tests.test_cartographer_runner import SPEC
from tests.test_catalog import BASE, CHILD, make_catalog

DEPLOY = ROOT / "deploy" / "agentcore"
ENV = {
    "ATLAS_BEDROCK_MODEL": MODEL,
    "ATLAS_BEDROCK_REGION": REGION,
    "ATLAS_BEDROCK_ALLOWED_MODELS": f"{MODEL}, example.model-2,",
    "ATLAS_BEDROCK_ALLOWED_REGIONS": REGION,
}
HANDLER = "atlas.agentcore_http.hosted_blueprint_handler"


class ServerTests(TempDirCase):
    def serve(self, config=SERVER, *answers):
        self.runner = Runner(*answers)
        server = create_server(config, host="127.0.0.1", port=0, model_runner=self.runner)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_port

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.request(method, path, body, headers or {})
            response = connection.getresponse()
            self.assertEqual(response.headers["Content-Type"], "application/json")
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def invoke(self, **payload):
        return self.request("POST", "/invocations", json.dumps({**REQUEST, **payload}))

    def raw(self, content):
        """The answer to bytes that no HTTP client would send, after which nothing follows."""
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as connection:
            connection.sendall(content)
            connection.shutdown(socket.SHUT_WR)
            with connection.makefile("rb") as answer:
                return answer.read().decode()

    def test_ping(self):
        self.serve()
        self.assertEqual(self.request("GET", "/ping"), (200, {"status": "Healthy"}))

    def test_blueprint(self):
        self.serve()
        origin = {"model_id": MODEL, "design_ref": None, "design_sha256": None}
        self.assertEqual(self.invoke(), (200, {"blueprint": SPEC, "provenance": origin}))
        self.assertEqual(len(self.runner.prompts), 1)

    def test_other_routes(self):
        self.serve()
        for method, path, status in (
            ("GET", "/PRIVATE", 404),
            ("GET", "/invocations", 404),
            ("POST", "/ping", 404),
            ("PUT", "/invocations", 501),
        ):
            with self.subTest(method, path=path):
                got, answer = self.request(method, path, b"" if method != "GET" else None)
                self.assertEqual(got, status)
                self.assertNotIn("PRIVATE", str(answer))
        self.assertEqual(self.runner.prompts, [])

    def test_refused_requests(self):
        self.serve()
        for payload in ({"repo_path": "/work"}, {"model_id": "x"}, {"design_ref": CHILD}):
            with self.subTest(payload):
                self.assertEqual(self.invoke(**payload)[0], 400)
        for body in (b"", b"PRIVATE", b"[]", b"\xff", b'{"x": NaN}', b"[" * 200_000):
            with self.subTest(body[:10]):
                status, answer = self.request("POST", "/invocations", body)
                self.assertEqual(status, 400)
                self.assertNotIn("PRIVATE", answer["error"])
        self.assertEqual(self.runner.prompts, [])

    def test_framing(self):
        self.serve()
        for headers, message in (
            ("", "Content-Length is required"),
            ("Content-Length: -1\r\n", "Content-Length is required"),
            ("Transfer-Encoding: chunked\r\nContent-Length: 0\r\n", "Content-Length is required"),
            ("Content-Length: 524289\r\n", "more than 524288"),
            ("Content-Length: 5\r\n", "ended early"),
        ):
            with self.subTest(headers):
                answer = self.raw(f"POST /invocations HTTP/1.1\r\n{headers}\r\n".encode())
                self.assertTrue(answer.startswith("HTTP/1.1 400 "), answer)
                self.assertIn(message, answer)
        self.assertNotIn("PRIVATE", self.raw(b"PRIVATE x y z\r\n\r\n"))

    def test_slow_request(self):
        self.serve()
        head = b"POST /invocations HTTP/1.1\r\nContent-Length: 5\r\n\r\n"
        with mock.patch.object(agentcore_http, "_BODY_SECONDS", 0):
            self.assertTrue(self.raw(head).startswith("HTTP/1.1 408 "))

    def test_catalog(self):
        catalog = make_catalog()
        catalog.write_to(self.root)
        namespaces = "org,team-a"
        env = {
            **ENV,
            "ATLAS_CATALOG_SOURCE": str(self.root),
            "ATLAS_CATALOG_ALLOWED_NAMESPACES": namespaces,
        }
        self.serve(config_from_env(env))
        status, answer = self.invoke(design_ref=CHILD)
        self.assertEqual((status, answer["provenance"]["design_ref"]), (200, CHILD))
        self.assertEqual(self.invoke(design_ref="org/none@1.0.0")[0], 400)
        with self.assertLogs("atlas.agentcore_http", "ERROR") as logs:
            status, answer = self.invoke(design_ref="other/brand@1.0.0")
        self.assertEqual((status, answer), (503, {"error": "the design catalog cannot be used"}))
        self.assertIn("is not allowed", logs.output[0])
        # Also what is blocked while the server runs, and a design that extends a blocked one.
        catalog.update(BASE, status="blocked")
        catalog.write_to(self.root)
        for ref in (BASE, CHILD):
            self.assertEqual(self.invoke(design_ref=ref)[0], 403)
        self.assertEqual(len(self.runner.prompts), 1)

    def test_errors(self):
        self.serve()
        for error, status in (
            (CatalogBlockedError("x"), 403),
            (AgentCoreError("x"), 400),
            (CatalogNotFoundError("x"), 400),
            (TimeoutError("PRIVATE"), 408),
            (CatalogError("PRIVATE"), 503),
            (CatalogIntegrityError("PRIVATE"), 503),
            (ValueError("PRIVATE"), 500),
            (KeyError("PRIVATE"), 500),
        ):
            with (
                self.subTest(error),
                mock.patch(HANDLER, side_effect=error),
                mock.patch.object(agentcore_http, "_LOGGER"),
            ):
                got, answer = self.invoke()
                self.assertEqual((got, list(answer)), (status, ["error"]))
                self.assertNotIn("PRIVATE", answer["error"])

    def test_unexpected_errors_are_logged_without_content(self):
        self.serve()
        with (
            mock.patch(HANDLER, side_effect=RuntimeError("PRIVATE")),
            self.assertLogs("atlas.agentcore_http", "DEBUG") as logs,
        ):
            self.invoke(user_feedback="PRIVATE")
        self.assertEqual(logs.output, ["ERROR:atlas.agentcore_http:unexpected error: RuntimeError"])

    def test_config_is_checked_at_the_start(self):
        for config in (
            replace(SERVER, model_id="other"),
            replace(SERVER, allowed_regions=()),
            replace(SERVER, deadline_seconds=0),
        ):
            with self.subTest(config), self.assertRaises(AgentCoreError):
                create_server(config, host="127.0.0.1", port=0)


class ConfigTests(unittest.TestCase):
    def test_bedrock(self):
        config = config_from_env(ENV)
        self.assertEqual(config, replace(SERVER, allowed_models=(MODEL, "example.model-2")))
        with mock.patch.dict("os.environ", ENV):
            self.assertEqual(config_from_env().model_id, MODEL)

    def test_required(self):
        for name in ENV:
            for value in (None, " ", ","):
                env = {**ENV, name: value}
                if value is None:
                    del env[name]
                with self.subTest(name, value=value), self.assertRaises(AgentCoreError):
                    config_from_env(env)
        with self.assertRaisesRegex(AgentCoreError, ", ".join(ENV)):
            config_from_env({})

    def test_not_allowed(self):
        for name in ("ATLAS_BEDROCK_MODEL", "ATLAS_BEDROCK_REGION"):
            with self.subTest(name), self.assertRaisesRegex(AgentCoreError, "is not allowed"):
                config_from_env({**ENV, name: "other"})

    def test_catalog(self):
        env = {**ENV, "ATLAS_CATALOG_SOURCE": "s3://example-catalog/designs"}
        for value in ({}, {"ATLAS_CATALOG_ALLOWED_NAMESPACES": " , "}):
            with self.assertRaisesRegex(AgentCoreError, "ATLAS_CATALOG_ALLOWED_NAMESPACES"):
                config_from_env({**env, **value})
        env["ATLAS_CATALOG_ALLOWED_NAMESPACES"] = "org, team-a"
        expected = CatalogConfig(
            "s3://example-catalog/designs",
            allowed_namespaces=("org", "team-a"),
            region=REGION,
            allowed_regions=(REGION,),
        )
        config = config_from_env(env)
        self.assertEqual(config.catalog, expected)
        self.assertEqual(config.catalog_allowed_namespaces, ("org", "team-a"))
        env |= {
            "ATLAS_CATALOG_EXPECTED_BUCKET_OWNER": "0" * 12,
            "ATLAS_CATALOG_REGION": "eu-west-1",
            "ATLAS_CATALOG_ALLOWED_REGIONS": "eu-west-1,eu-west-2",
            "ATLAS_CATALOG_AWS_PROFILE": "catalog",
        }
        self.assertEqual(
            config_from_env(env).catalog,
            replace(
                expected,
                expected_bucket_owner="0" * 12,
                region="eu-west-1",
                allowed_regions=("eu-west-1", "eu-west-2"),
                aws_profile="catalog",
            ),
        )
        for name, value in (
            ("ATLAS_CATALOG_SOURCE", "https://example.com"),
            ("ATLAS_CATALOG_EXPECTED_BUCKET_OWNER", "me"),
            ("ATLAS_CATALOG_REGION", "us-west-2"),
        ):
            with self.subTest(name), self.assertRaises((AgentCoreError, CatalogError)):
                config_from_env({**env, name: value})

    def test_main(self):
        with mock.patch.object(agentcore_http.logging, "basicConfig"):
            with (
                mock.patch.dict("os.environ", {"ATLAS_BEDROCK_MODEL": ""}),
                self.assertLogs("atlas.agentcore_http", "ERROR") as logs,
            ):
                self.assertEqual(agentcore_http.main(), 1)
            self.assertIn("ATLAS_BEDROCK_MODEL", logs.output[0])
            with (
                mock.patch.dict("os.environ", ENV),
                mock.patch.object(agentcore_http, "_Server") as server,
            ):
                server.return_value.server_port = 8080
                server.return_value.__enter__ = server.return_value.__exit__ = mock.Mock(
                    return_value=None
                )
                self.assertEqual(agentcore_http.main(), 0)
            self.assertEqual(server.call_args.args[0], ("0.0.0.0", 8080))
            server.return_value.serve_forever.assert_called_once_with()


class TemplateTests(unittest.TestCase):
    def statements(self, name):
        policy = json.loads((DEPLOY / f"iam-{name}-policy.json").read_text(encoding="utf-8"))
        self.assertEqual(policy["Version"], "2012-10-17")
        return {statement["Sid"]: statement for statement in policy["Statement"]}

    def test_only_placeholders(self):
        paths = sorted(DEPLOY.iterdir(), key=lambda path: path.name)
        self.assertEqual(
            [path.name for path in paths],
            sorted(
                ["Dockerfile", "README.md"]
                + [
                    f"iam-{name}-policy.json"
                    for name in ("caller", "execution-role", "resource", "trust")
                ]
            ),
        )
        for path in paths:
            text = path.read_text(encoding="utf-8")
            with self.subTest(path.name):
                self.assertNotRegex(text, r"\d{12}")
                for region, account in re.findall(r"arn:aws:[a-z0-9-]+:([^:]*):([^:]*):", text):
                    self.assertIn(region, ("", "<REGION>"))
                    self.assertIn(account, ("", "<ACCOUNT_ID>"))

    def test_dockerfile(self):
        text = (DEPLOY / "Dockerfile").read_text(encoding="utf-8")
        for line in (
            "FROM --platform=linux/arm64 python:3.12-slim",
            "RUN pip install --no-cache-dir '.[agentcore]' \\",
            "USER 10001",
            "EXPOSE 8080",
            'CMD ["python", "-m", "atlas.agentcore_http"]',
        ):
            self.assertIn(line, text.splitlines())
        for source in re.search(r"^COPY (.+) \./$", text, re.MULTILINE)[1].split():
            self.assertTrue((ROOT / source).is_file(), source)

    def test_trust(self):
        [statement] = self.statements("trust").values()
        self.assertEqual(statement["Principal"], {"Service": "bedrock-agentcore.amazonaws.com"})
        self.assertEqual(
            statement["Condition"],
            {
                "StringEquals": {"aws:SourceAccount": "<ACCOUNT_ID>"},
                "ArnLike": {"aws:SourceArn": "arn:aws:bedrock-agentcore:<REGION>:<ACCOUNT_ID>:*"},
            },
        )

    def test_execution_role(self):
        statements = self.statements("execution-role")
        actions = set()
        for sid, statement in statements.items():
            given = statement["Action"]
            actions.update([given] if isinstance(given, str) else given)
            if sid != "EcrLoginHasNoResourceLevel":
                self.assertNotEqual(statement["Resource"], "*")
        self.assertEqual(
            actions,
            {
                "bedrock:InvokeModel",
                "logs:CreateLogGroup",
                "logs:CreateLogStream",
                "logs:DescribeLogStreams",
                "logs:PutLogEvents",
                "ecr:BatchGetImage",
                "ecr:GetDownloadUrlForLayer",
                "ecr:GetAuthorizationToken",
                "s3:GetObject",
            },
        )
        self.assertEqual(
            statements["EcrLoginHasNoResourceLevel"]["Action"], "ecr:GetAuthorizationToken"
        )

    def test_caller(self):
        [statement] = self.statements("caller").values()
        self.assertEqual(statement["Action"], "bedrock-agentcore:InvokeAgentRuntime")
        for resource in statement["Resource"]:
            self.assertIn(":runtime/<RUNTIME_ID>", resource)
            self.assertNotIn("*", resource)

    def test_resource(self):
        statements = self.statements("resource")
        allowed = statements["AllowCiAndDeveloperRoles"]
        others = statements["DenyEveryOtherRole"]
        self.assertEqual([s["Effect"] for s in statements.values()], ["Allow", "Deny", "Deny"])
        self.assertEqual(
            others["Condition"]["ArnNotEquals"]["aws:PrincipalArn"], allowed["Principal"]["AWS"]
        )
        never = statements["NeverActForAUser"]
        self.assertEqual(never["Action"], "bedrock-agentcore:InvokeAgentRuntimeForUser")
        self.assertEqual(never["Principal"], {"AWS": "*"})
        self.assertNotIn("Condition", never)
