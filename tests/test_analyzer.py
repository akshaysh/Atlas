import json
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

# `unittest discover -s tests` does not import tests/__init__.py, so the src
# layout has to be put on the path here too.
_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from repo_atlas.analyzer import analyze_repo  # noqa: E402


class AnalyzerTestCase(unittest.TestCase):
    def analyze(self, files, **kwargs):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for relative, text in files.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(textwrap.dedent(text), encoding="utf-8")
        self.root = root
        return analyze_repo(root, **kwargs).to_dict()

    @staticmethod
    def edges(graph):
        return [(d["source"], d["target"]) for d in graph["dependencies"]]

    @staticmethod
    def modules(graph):
        return {m["name"]: m for m in graph["modules"]}

    @staticmethod
    def flows(graph):
        return {f["label"]: f for f in graph["flows"]}


class TestImports(AnalyzerTestCase):
    def test_absolute_relative_and_external(self):
        graph = self.analyze({
            "src/pkg/__init__.py": "",
            "src/pkg/a.py": """
                import os, requests.sessions
                import pkg.b
                from . import c
                from .sub.d import thing
                from pkg.sub import d
                from pkg.missing import nothing
            """,
            "src/pkg/b.py": "",
            "src/pkg/c.py": "",
            "src/pkg/sub/__init__.py": "from .. import b",
            "src/pkg/sub/d.py": "thing = 1",
        })
        self.assertEqual(self.edges(graph), [
            ("pkg.a", "pkg.b"), ("pkg.a", "pkg.c"), ("pkg.a", "pkg.sub.d"),
            ("pkg.sub", "pkg.b"),
        ])
        self.assertEqual(self.modules(graph)["pkg.a"]["external_imports"], ["os", "requests"])
        self.assertEqual(self.modules(graph)["pkg.a"]["package"], "pkg")

    def test_imports_from_a_nested_project_directory(self):
        graph = self.analyze({
            "backend/app/__init__.py": "",
            "backend/app/x.py": "",
            "backend/app/y.py": "from app import x",
        })
        self.assertEqual(self.edges(graph), [("backend.app.y", "backend.app.x")])

    def test_skipped_directories(self):
        graph = self.analyze({
            "keep.py": "import dropped",
            **{f"{d}/dropped.py": "" for d in (
                ".git", ".venv", "venv", "__pycache__", "node_modules",
                ".rw2-clones", ".hidden")},
        })
        self.assertEqual(list(self.modules(graph)), ["keep"])
        self.assertEqual(graph["dependencies"], [])

    def test_cycles(self):
        graph = self.analyze({
            "a.py": "import b",
            "b.py": "import c",
            "c.py": "import a",
            "d.py": "import a",
        })
        self.assertEqual(graph["cycles"], [["a", "b", "c"]])


class TestLayers(AnalyzerTestCase):
    def test_classification(self):
        expected = {
            "app.main": "entrypoint",
            "app.api.users": "controller",
            "app.services.users": "service",
            "app.user_model": "model",
            "app.db": "storage",
            "app.util": "other",
            "tests.test_service": "other",
        }
        graph = self.analyze({name.replace(".", "/") + ".py": "" for name in expected})
        self.assertEqual(
            {m["name"]: m["layer"] for m in graph["modules"]}, expected)


class TestFlows(AnalyzerTestCase):
    FILES = {
        "app/__init__.py": "",
        "app/routes.py": """
            from fastapi import APIRouter
            from .service import UserService, ping
            from . import repo as storage

            router = APIRouter()
            service = UserService()

            @router.get("/users")
            def list_users():
                return service.all()

            @router.delete("/users/{uid}")
            async def delete_user(uid):
                storage.remove(uid)
                ping()

            def create_app(app):
                @app.route("/f", methods=["POST", "GET"])
                def index():
                    UserService().all()

            @cache.get("key")
            def not_a_route():
                pass
        """,
        "app/service.py": """
            from app.repo import fetch

            class Base:
                def audit(self):
                    pass

            class UserService(Base):
                def all(self):
                    self.audit()
                    return fetch()

            def ping():
                ping()
                pong()

            def pong():
                ping()
        """,
        "app/repo.py": """
            def fetch():
                return []

            def remove(uid):
                fetch()
        """,
        "app/__main__.py": "from app.cli import main\nraise SystemExit(main())",
        "app/cli.py": """
            def main():
                helper(len([]))

            def helper(n):
                unknown.thing()

            if __name__ == "__main__":
                main()
        """,
    }

    def test_http_routes(self):
        flows = self.flows(self.analyze(self.FILES))
        self.assertEqual(flows["GET /users"], {
            "kind": "http_route",
            "label": "GET /users",
            "module": "app.routes",
            "entrypoint": "app.routes:list_users",
            "steps": [
                "app.routes:list_users", "app.service:UserService.all",
                "app.service:Base.audit", "app.repo:fetch",
            ],
        })
        self.assertEqual(flows["DELETE /users/{uid}"]["steps"], [
            "app.routes:delete_user", "app.repo:remove", "app.repo:fetch",
            "app.service:ping", "app.service:pong",
        ])
        self.assertEqual(flows["GET,POST /f"]["entrypoint"], "app.routes:create_app.index")
        self.assertEqual(len([f for f in flows.values() if f["kind"] == "http_route"]), 3)

    def test_cli_entrypoints(self):
        flows = self.flows(self.analyze(self.FILES))
        self.assertEqual(flows["__main__ (app.__main__)"]["steps"], [
            "app.__main__:__main__", "app.cli:main", "app.cli:helper",
        ])
        self.assertEqual(flows["__main__ (app.cli)"]["kind"], "cli_entrypoint")

    def test_max_depth(self):
        flows = self.flows(self.analyze(self.FILES, max_depth=1))
        self.assertEqual(flows["DELETE /users/{uid}"]["steps"], [
            "app.routes:delete_user", "app.repo:remove", "app.service:ping",
        ])

    def test_parameters_shadow_module_names(self):
        graph = self.analyze({"m.py": """
            def run():
                pass

            def main(run):
                run()
        """})
        self.assertEqual(graph["flows"][0]["steps"], ["m:main"])


class TestRobustness(AnalyzerTestCase):
    def test_syntax_errors_are_recorded(self):
        graph = self.analyze({"bad.py": "def (:", "good.py": "import bad"})
        self.assertEqual([e["path"] for e in graph["parse_errors"]], ["bad.py"])
        self.assertIn("SyntaxError", graph["parse_errors"][0]["error"])
        self.assertEqual(self.edges(graph), [("good", "bad")])

    def test_target_code_is_not_executed(self):
        self.analyze({"boom.py": "open(__file__ + '.ran', 'w')"})
        self.assertFalse((self.root / "boom.py.ran").exists())

    def test_deterministic_and_serializable(self):
        first = self.analyze(TestFlows.FILES)
        second = analyze_repo(self.root).to_dict()
        self.assertEqual(json.dumps(first), json.dumps(second))

    def test_invalid_arguments(self):
        with self.assertRaises(NotADirectoryError):
            analyze_repo(Path("does-not-exist"))
        with self.assertRaises(ValueError):
            analyze_repo(Path("."), max_depth=-1)


if __name__ == "__main__":
    unittest.main()
