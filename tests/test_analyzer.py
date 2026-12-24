import json
import tempfile
import textwrap
import unittest
from pathlib import Path

from repo_atlas.analysis.analyzer import analyze_repo
from tests.helpers import write_files


class AnalyzerTestCase(unittest.TestCase):
    def analyze(self, files, **kwargs):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        write_files(root, {name: textwrap.dedent(text) for name, text in files.items()})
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
        graph = self.analyze(
            {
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
            }
        )
        self.assertEqual(
            self.edges(graph),
            [
                ("pkg.a", "pkg.b"),
                ("pkg.a", "pkg.c"),
                ("pkg.a", "pkg.sub.d"),
                ("pkg.sub", "pkg.b"),
            ],
        )
        self.assertEqual(self.modules(graph)["pkg.a"]["external_imports"], ["os", "requests"])
        self.assertEqual(self.modules(graph)["pkg.a"]["package"], "pkg")

    def test_imports_from_a_nested_project_directory(self):
        graph = self.analyze(
            {
                "backend/app/__init__.py": "",
                "backend/app/x.py": "",
                "backend/app/y.py": "from app import x",
            }
        )
        self.assertEqual(self.edges(graph), [("backend.app.y", "backend.app.x")])
        self.assertEqual({m["package"] for m in graph["modules"]}, {"app"})

    def test_imports_from_a_namespace_directory_in_a_nested_project(self):
        graph = self.analyze(
            {
                "backend/app/__init__.py": "",
                "backend/app/x.py": "def run():\n    pass",
                "backend/app/namespace/helper.py": "",
                "backend/app/namespace/y.py": """
                import helper
                from app import x

                def main():
                    x.run()
            """,
            }
        )
        source = "backend.app.namespace.y"
        self.assertEqual(
            self.edges(graph),
            [
                (source, "backend.app.namespace.helper"),
                (source, "backend.app.x"),
            ],
        )
        self.assertEqual(self.modules(graph)[source]["external_imports"], [])
        self.assertEqual(graph["flows"][0]["steps"], [f"{source}:main", "backend.app.x:run"])

    def test_package_grouping(self):
        graph = self.analyze(
            {
                "top.py": "",
                "src/pkg/__init__.py": "",
                "src/pkg/namespace/m.py": "",
                "services/pkg2/sub/__init__.py": "",
                "services/pkg2/__init__.py": "",
                "loose/m.py": "",
            }
        )
        self.assertEqual(
            {m["name"]: m["package"] for m in graph["modules"]},
            {
                "top": "",
                "pkg": "pkg",
                "pkg.namespace.m": "pkg",
                "services.pkg2": "pkg2",
                "services.pkg2.sub": "pkg2",
                "loose.m": "loose",
            },
        )

    def test_skipped_directories(self):
        graph = self.analyze(
            {
                "keep.py": "import dropped",
                **{
                    f"{d}/dropped.py": ""
                    for d in (
                        ".git",
                        ".venv",
                        "venv",
                        "env",
                        "ENV",
                        "__pycache__",
                        "node_modules",
                        ".clones",
                        ".hidden",
                        "build",
                        "dist",
                        "site-packages",
                        "htmlcov",
                        "demo.egg-info",
                    )
                },
            }
        )
        self.assertEqual(list(self.modules(graph)), ["keep"])
        self.assertEqual(graph["dependencies"], [])

    def test_cycles(self):
        graph = self.analyze(
            {
                "a.py": "import b",
                "b.py": "import c",
                "c.py": "import a",
                "d.py": "import a",
            }
        )
        self.assertEqual(graph["cycles"], [["a", "b", "c"]])

    def test_type_checking_and_lazy_imports_are_not_cycles(self):
        graph = self.analyze(
            {
                "a.py": """
                from typing import TYPE_CHECKING
                if TYPE_CHECKING:
                    import b
                def run():
                    import c
                    return c
            """,
                "b.py": "import a",
                "c.py": "import a",
            }
        )
        self.assertEqual(graph["cycles"], [])
        self.assertIn(("a", "b"), self.edges(graph))
        self.assertIn(("a", "c"), self.edges(graph))

    def test_not_type_checking_else_branch_is_not_a_cycle(self):
        graph = self.analyze(
            {
                "a.py": """
                import typing
                if not typing.TYPE_CHECKING:
                    x = 1
                else:
                    import b
            """,
                "b.py": "import a",
            }
        )
        self.assertEqual(graph["cycles"], [])

    def test_atlas_itself_has_no_cycles(self):
        repo_root = Path(__file__).resolve().parents[1]
        self.assertEqual(analyze_repo(repo_root).cycles, ())


class TestPackageExports(AnalyzerTestCase):
    """A name bound by ``__init__.py`` wins over a same-named submodule."""

    def check(self, initializer, consumer, **extra):
        graph = self.analyze(
            {
                "pkg/__init__.py": initializer,
                "pkg/service.py": "def run():\n    pass",
                "pkg/run.py": "import cli",
                "cli.py": consumer + "\n",
                **extra,
            }
        )
        return graph, self.flows(graph)["main() (cli)"]["steps"]

    def test_exported_function(self):
        for initializer in (
            "from pkg.service import run",
            "from .service import run",
            "from .service import *",
        ):
            for consumer in (
                "from pkg import run\ndef main():\n    run()",
                "import pkg\ndef main():\n    pkg.run()",
                "import pkg as p\ndef main():\n    p.run()",
            ):
                with self.subTest(initializer=initializer, consumer=consumer):
                    graph, steps = self.check(initializer, consumer)
                    self.assertEqual(steps, ["cli:main", "pkg.service:run"])
                    self.assertIn(("cli", "pkg"), self.edges(graph))
                    self.assertNotIn(("cli", "pkg.run"), self.edges(graph))
                    self.assertEqual(graph["cycles"], [])

    def test_submodule_when_not_exported(self):
        for initializer in (
            "",
            "from . import run",
            "from pkg import run",
            "import pkg.run as run",
            "run: object",
            "__all__ = []\nfrom .hidden import *",
        ):
            with self.subTest(initializer=initializer):
                graph, steps = self.check(
                    initializer,
                    "from pkg import run\ndef main():\n    run.go()",
                    **{
                        "pkg/run.py": "import cli\ndef go():\n    pass",
                        "pkg/hidden.py": "__all__ = []\ndef run():\n    pass",
                    },
                )
                self.assertEqual(steps, ["cli:main", "pkg.run:go"])
                self.assertIn(("cli", "pkg.run"), self.edges(graph))
                self.assertEqual(graph["cycles"][0][0], "cli")

    def test_wildcard_import_in_the_caller(self):
        graph = self.analyze(
            {
                "pkg/__init__.py": "",
                "pkg/service.py": """
                def run():
                    pass

                def _private():
                    pass

                class Worker:
                    def work(self):
                        pass
            """,
                "pkg/limited.py": "__all__ = []\ndef hidden():\n    pass",
                "cli.py": """
                from pkg.service import *
                from pkg.limited import *

                def main():
                    run()
                    Worker().work()
                    _private()
                    hidden()
            """,
            }
        )
        self.assertEqual(
            self.flows(graph)["main() (cli)"]["steps"],
            [
                "cli:main",
                "pkg.service:run",
                "pkg.service:Worker",
                "pkg.service:Worker.work",
            ],
        )

    def test_circular_star_imports_terminate(self):
        graph, steps = self.check(
            "from .a import *",
            "from pkg import run\ndef main():\n    run()",
            **{"pkg/a.py": "from pkg import *"},
        )
        self.assertEqual(steps, ["cli:main"])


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
        self.assertEqual({m["name"]: m["layer"] for m in graph["modules"]}, expected)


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
        self.assertEqual(
            flows["GET /users"],
            {
                "kind": "http_route",
                "label": "GET /users",
                "module": "app.routes",
                "entrypoint": "app.routes:list_users",
                "steps": [
                    "app.routes:list_users",
                    "app.service:UserService.all",
                    "app.service:Base.audit",
                    "app.repo:fetch",
                ],
            },
        )
        self.assertEqual(
            flows["DELETE /users/{uid}"]["steps"],
            [
                "app.routes:delete_user",
                "app.repo:remove",
                "app.repo:fetch",
                "app.service:ping",
                "app.service:pong",
            ],
        )
        self.assertEqual(flows["GET,POST /f"]["entrypoint"], "app.routes:create_app.index")
        self.assertEqual(len([f for f in flows.values() if f["kind"] == "http_route"]), 3)

    def test_all_http_decorators(self):
        graph = self.analyze({"api.py": """
            router = APIRouter()

            @router.api_route("/items", methods=["POST", "GET"])
            def items():
                pass

            @router.api_route(path="/default")
            def default():
                pass

            @router.head("/h")
            def head():
                pass

            @router.options("/o")
            def options():
                pass

            @router.trace("/t")
            def trace():
                pass
        """})
        self.assertEqual(
            sorted(self.flows(graph)),
            [
                "GET /default",
                "GET,POST /items",
                "HEAD /h",
                "OPTIONS /o",
                "TRACE /t",
            ],
        )

    def test_router_and_blueprint_prefixes(self):
        graph = self.analyze(
            {
                "app/__init__.py": "",
                "app/users.py": """
                from fastapi import APIRouter
                router = APIRouter(prefix="/users")

                @router.get("/{uid}")
                def get_user(uid):
                    pass

                @router.get("/")
                def list_users():
                    pass
            """,
                "app/api.py": """
                from fastapi import APIRouter
                from .users import router as users_router
                api_router = APIRouter(prefix="/v1")
                api_router.include_router(users_router)
            """,
                "app/web.py": """
                from flask import Blueprint
                bp = Blueprint("web", __name__, url_prefix="/pages")

                @bp.route("/home")
                def home():
                    pass
            """,
                "app/main.py": """
                from fastapi import FastAPI
                from flask import Flask
                from . import api, web
                app = FastAPI()
                app.include_router(api.api_router, prefix="/api")
                flask_app = Flask(__name__)
                flask_app.register_blueprint(web.bp, url_prefix="/site")
            """,
            }
        )
        routes = sorted(f["label"] for f in graph["flows"] if f["kind"] == "http_route")
        self.assertEqual(
            routes,
            [
                "GET /api/v1/users/",
                "GET /api/v1/users/{uid}",
                "GET /site/pages/home",
            ],
        )

    def test_pyproject_scripts_and_click_commands(self):
        graph = self.analyze(
            {
                "pyproject.toml": """
                [project]
                name = "demo"
                [project.scripts]
                mytool = "demo.runner:start"
                mytool-alias = "demo.runner:start"
            """,
                "src/demo/__init__.py": "",
                "src/demo/core.py": "def work():\n    pass",
                "src/demo/runner.py": """
                from .core import work
                def start():
                    work()
            """,
                "src/demo/commands.py": """
                import click
                from .core import work

                @click.group()
                def cli():
                    pass

                @cli.command("build")
                def build_cmd():
                    work()
            """,
            }
        )
        flows = self.flows(graph)
        self.assertEqual(
            flows["mytool (demo.runner)"]["steps"], ["demo.runner:start", "demo.core:work"]
        )
        self.assertNotIn("mytool-alias (demo.runner)", flows)
        self.assertEqual(
            flows["build (demo.commands)"]["steps"], ["demo.commands:build_cmd", "demo.core:work"]
        )
        self.assertIn("cli (demo.commands)", flows)
        self.assertEqual(self.modules(graph)["demo.runner"]["layer"], "entrypoint")
        self.assertEqual(self.modules(graph)["demo.commands"]["layer"], "entrypoint")

    def test_click_groups_of_other_modules_and_default_names(self):
        graph = self.analyze(
            {
                "demo/__init__.py": "",
                "demo/root.py": """
                import typer
                app = typer.Typer()

                @app.command()
                def sync_all():
                    pass
            """,
                "demo/direct.py": """
                from demo.root import app

                @app.command()
                def push_now():
                    pass
            """,
                "demo/dotted.py": """
                from demo import root

                @root.app.command("named_so")
                def anything():
                    pass
            """,
                "demo/bot.py": """
                from demo.chat import bot

                @bot.command()
                def hello():
                    pass
            """,
                "demo/chat.py": "bot = object()",
            }
        )
        self.assertEqual(
            set(self.flows(graph)),
            {"sync-all (demo.root)", "push-now (demo.direct)", "named_so (demo.dotted)"},
        )

    def test_cli_entrypoints(self):
        flows = self.flows(self.analyze(self.FILES))
        self.assertEqual(
            flows["__main__ (app.__main__)"]["steps"],
            [
                "app.__main__:__main__",
                "app.cli:main",
                "app.cli:helper",
            ],
        )
        self.assertEqual(flows["__main__ (app.cli)"]["kind"], "cli_entrypoint")

    def test_unreachable_main_branches_are_not_traced(self):
        work = """
            def main():
                pass

            def imported_only():
                pass
        """
        for code in (
            'if __name__ == "__main__":\n    main()\nelse:\n    imported_only()',
            'if __name__ != "__main__":\n    imported_only()\nelse:\n    main()',
            'if not __name__ == "__main__":\n    imported_only()\nmain()',
            'main() if "__main__" == __name__ else imported_only()',
        ):
            for filename in ("__main__.py", "run.py"):
                # Only an ``==`` guard or the filename marks a module as runnable.
                if filename == "run.py" and not code.startswith("if __name__ =="):
                    continue
                with self.subTest(code=code, filename=filename):
                    graph = self.analyze(
                        {
                            "work.py": work,
                            filename: f"from work import main, imported_only\n{code}\n",
                        }
                    )
                    name = filename.removesuffix(".py")
                    self.assertEqual(
                        self.flows(graph)[f"__main__ ({name})"]["steps"],
                        [f"{name}:__main__", "work:main"],
                    )

    def test_max_depth(self):
        flows = self.flows(self.analyze(self.FILES, max_depth=1))
        self.assertEqual(
            flows["DELETE /users/{uid}"]["steps"],
            [
                "app.routes:delete_user",
                "app.repo:remove",
                "app.service:ping",
            ],
        )

    def test_parameters_shadow_module_names(self):
        graph = self.analyze({"m.py": """
            def run():
                pass

            def main(run):
                run()
        """})
        self.assertEqual(graph["flows"][0]["steps"], ["m:main"])


class TestRouters(AnalyzerTestCase):
    def test_annotated_router(self):
        graph = self.analyze({"m.py": """
                    from fastapi import APIRouter, FastAPI
                    users: APIRouter = APIRouter(prefix="/users")
                    @users.get("/x")
                    def f(): pass
                    api: FastAPI = FastAPI()
                    @api.get("/y")
                    def g(): pass
                """})
        self.assertEqual(set(self.flows(graph)), {"GET /users/x", "GET /y"})

    def test_router_from_another_module(self):
        graph = self.analyze(
            {
                "pkg/__init__.py": "from .routers import things",
                "pkg/routers.py": """
                    from fastapi import APIRouter
                    users_router = APIRouter(prefix="/users")
                    things = APIRouter(prefix="/things")
                """,
                "pkg/views.py": """
                    from . import routers, things
                    from .routers import users_router
                    @users_router.get("/a")
                    def f(): pass
                    @things.get("/b")
                    def g(): pass
                    @routers.things.get("/c")
                    def h(): pass
                """,
            }
        )
        self.assertEqual(set(self.flows(graph)), {"GET /users/a", "GET /things/b", "GET /things/c"})

    def test_script_that_the_package_imports(self):
        graph = self.analyze(
            {
                "pyproject.toml": """
                    [project]
                    name = "p"
                    [project.scripts]
                    tool = "pkg:run"
                """,
                "pkg/__init__.py": "from .commands import run",
                "pkg/commands.py": "def run(): pass",
            }
        )
        flow = self.flows(graph)["tool (pkg.commands)"]
        self.assertEqual(flow["entrypoint"], "pkg.commands:run")


class TestChosenCommands(AnalyzerTestCase):
    CLI = """
        def _parser(): pass
        def _init_parser(): pass
        def _check_parser(): pass
        def load(): pass
        def save(): pass
        def lint(): pass
        def _analyze(args):
            load()
            save()
        def _init(args): save()
        def _check(args): lint()

        _COMMANDS = {"init": (_init_parser, _init), "check": (_check_parser, _check)}
        _RUN = {"init": _init, "check": _check}

    """

    def steps(self, main, extra="", **files):
        """The steps of each flow of a ``main(argv)`` with this body, by label suffix."""
        code = textwrap.dedent(self.CLI) + textwrap.dedent(extra) + "\ndef main(argv):\n"
        code += textwrap.indent(textwrap.dedent(main), "    ")
        graph = self.analyze({"cli.py": code, **{f"{k}.py": v for k, v in files.items()}})
        return [
            (
                flow["label"].removeprefix("main() (cli)"),
                [step.removeprefix("cli:") for step in flow["steps"][1:]],
            )
            for flow in graph["flows"]
            if flow["module"] == "cli"
        ]

    INIT = (": _init", ["_init", "save"])
    CHECK = (": _check", ["_check", "lint"])
    ANALYZE = (": _analyze", ["_analyze", "load", "save"])
    UNKNOWN = [("", [])]

    def test_one_flow_per_command_in_source_order(self):
        self.assertEqual(
            self.steps("""
            parser, run = _parser, _analyze
            if argv and argv[0] in _COMMANDS:
                parser, run = _COMMANDS[argv[0]]
            args = parser().parse_args(argv)
            return run(args)
        """),
            [self.ANALYZE, self.INIT, self.CHECK],
        )

    def test_supported_choices(self):
        both = [self.INIT, self.CHECK]
        for main, expected in (
            ("run = _RUN[argv[0]]\nrun(argv)", both),
            ("run = _RUN.get(argv[0])\nif run:\n    run(argv)", both),
            ("run = _RUN.get(argv[0], None)\nrun(argv)", both),
            ("run = _RUN.get(argv[0], _analyze)\nrun(argv)", [*both, self.ANALYZE]),
            (
                "_, run = _COMMANDS.get(argv[0], (_parser, _analyze))\nrun(argv)",
                [*both, self.ANALYZE],
            ),
            ("_RUN[argv[0]](argv)", both),
            ("_RUN.get(argv[0])(argv)", both),
            ("run: object\nif argv:\n    run = _init\nelse:\n    run = _check\nrun(argv)", both),
            (
                "run = _RUN[argv[0]]\ndef inner():\n    run(argv)\ninner()",
                [(label, ["main.inner", *steps]) for label, steps in both],
            ),
            # Only one function is possible: a direct call.
            ("run = _init\nrun(argv)", [("", self.INIT[1])]),
            ("run = _init\nif argv:\n    run = _init\nrun(argv)", [("", self.INIT[1])]),
            ("_RUN['check'](argv)", [("", self.CHECK[1])]),
            ("_RUN.get('check')(argv)", [("", self.CHECK[1])]),
            # The default is possible only if the key can be missing.
            ("run = _RUN.get('check', _analyze)\nrun(argv)", [("", self.CHECK[1])]),
            ("run = _RUN.get('check', argv)\nrun(argv)", [("", self.CHECK[1])]),
            ("_RUN.get('check', _analyze)(argv)", [("", self.CHECK[1])]),
            (
                "_, run = _COMMANDS.get('check', (_parser, _analyze))\nrun(argv)",
                [("", self.CHECK[1])],
            ),
            ("run = _RUN.get('missing', _analyze)\nrun(argv)", [("", self.ANALYZE[1])]),
        ):
            with self.subTest(main=main):
                self.assertEqual(self.steps(main), expected)

    def test_literal_keys(self):
        init, check, analyze = (("", steps) for _, steps in (self.INIT, self.CHECK, self.ANALYZE))
        for table, key, expected in (
            ("{-1: _init, 1: _check}", "-1", [init]),
            ("{('a', 1): _init, ('a', 2): _check}", "('a', 2)", [check]),
            ("{'a': _init, 'a': _check}", "'a'", [check]),
            # KEY may be 'a', but a later 'a' replaces what it gave.
            ("{KEY: _init, 'a': _check}", "'a'", [check]),
            ("{'a': _init, KEY: _init, 'a': _check}", "'a'", [check]),
            ("{'a': _init, KEY: _check, 'b': _analyze}", "'a'", [self.INIT, self.CHECK]),
            ("{KEY: _init, 'b': _check}", "'a'", [self.INIT, self.ANALYZE]),
            ("{'b': _check}", "'a'", [analyze]),
        ):
            with self.subTest(table=table, key=key):
                self.assertEqual(
                    self.steps(f"T.get({key}, _analyze)(argv)", f"T = {table}"), expected
                )

    def test_anything_unknown_is_not_followed(self):
        for main in (
            "run = _init\nif argv:\n    run = argv[0]\nrun(argv)",
            "run = argv.pop()\nrun = _init\nrun(argv)",
            "run = None\nrun = _RUN.get(argv[0])\nrun(argv)",
            "run = _RUN.get(argv[0], argv)\nrun(argv)",
            "run = _RUN['missing']\nrun(argv)",
            "run = _COMMANDS[argv[0]]\nrun(argv)",
            "a, b, run = _COMMANDS[argv[0]]\nrun(argv)",
            "*_, run = _COMMANDS[argv[0]]\nrun(argv)",
            "run = _init\nfor run in argv:\n    pass\nrun(argv)",
            "run = _init\ntry:\n    pass\nexcept OSError as run:\n    pass\nrun(argv)",
            "run = _init\nwith argv as run:\n    pass\nrun(argv)",
            "run = _init\nmatch argv:\n    case [*run]:\n        pass\nrun(argv)",
            "run = _init\nif (run := argv[0]):\n    run(argv)",
            "run = _init\nrun += argv\nrun(argv)",
            "run = _init\nfrom os import abort as run\nrun(argv)",
            "global run\nrun = _init\nrun(argv)",
            "run = _init\ndef change():\n    nonlocal run\n    run = argv\nrun(argv)",
            "_RUN = argv\n_RUN[0](argv)",
            "argv = _init\nargv()",
        ):
            with self.subTest(main=main):
                self.assertEqual(self.steps(main), self.UNKNOWN)

    def test_tables_that_are_not_complete_literals_are_not_followed(self):
        for extra in (
            "_RUN['x'] = print",
            "_RUN.update(x=print)",
            "_RUN |= {'x': print}",
            "_RUN = {'x': _init}",
            "def register(f):\n    _RUN[f.__name__] = f",
            "def reset():\n    global _RUN\n    _RUN = {}",
            "alias = _RUN\nalias['x'] = print",
        ):
            with self.subTest(extra=extra):
                self.assertEqual(self.steps("_RUN[argv[0]](argv)", extra), self.UNKNOWN)
        for table in (
            "{**_RUN}",
            "{'a': _init, 'b': print}",
            "{'a': lambda: 0}",
            "{}",
            "dict(a=_init)",
            "{'a': [_init]}",
        ):
            with self.subTest(table=table):
                self.assertEqual(self.steps("T[argv[0]](argv)", f"T = {table}"), self.UNKNOWN)

    def test_imported_tables(self):
        table = "def go(): pass\ndef stop(): pass\nT = {'go': go, 'stop': stop}\n"
        expected = [(": go", ["table:go"]), (": stop", ["table:stop"])]
        for main in ("from table import T\nT[argv[0]]()", "import table\ntable.T[argv[0]]()"):
            with self.subTest(main=main):
                self.assertEqual(self.steps(main, table=table), expected)
                # Another module's table of the same name is another table.
                self.assertEqual(
                    self.steps(main, table=table, other="T = {}\nT['x'] = 1"), expected
                )
                for change in (
                    "import table\ntable.T['x'] = print",
                    "def f():\n    from table import T as t\n    t.update(x=print)",
                ):
                    self.assertEqual(self.steps(main, table=table, plugin=change), self.UNKNOWN)

    def test_splits_at_the_call_that_reaches_most(self):
        extra = """
            def big(): _analyze(0)
            def small(): pass
            def tiny(): pass
        """
        self.assertEqual(
            self.steps(
                """
            first = small
            if argv: first = tiny
            first()
            second = tiny
            if argv: second = big
            second()
            lint()
        """,
                extra,
            ),
            [(": tiny", ["tiny", "lint"]), (": big", ["big", "_analyze", "load", "save", "lint"])],
        )
        self.assertEqual(
            self.steps(
                """
            first = small
            if argv: first = tiny
            second = _parser
            if argv: second = lint
            first()
            second()
        """,
                extra,
            ),
            [(": small", ["small"]), (": tiny", ["tiny"])],
        )

    def test_depth_bounds_the_choice(self):
        graph = self.analyze(
            {"m.py": """
            def a(): b()
            def b(): pass
            T = {1: a, 2: b}
            def main(x): T[x]()
        """},
            max_depth=1,
        )
        self.assertEqual(
            [f["steps"] for f in graph["flows"]], [["m:main", "m:a"], ["m:main", "m:b"]]
        )
        flows = analyze_repo(self.root, max_depth=0).flows
        self.assertEqual([(f.label, f.steps) for f in flows], [("main() (m)", ("m:main",))])

    def test_main_guard_and_properties(self):
        graph = self.analyze({"m.py": """
            def a(): pass
            def b(): pass
            T = {1: a, 2: b}
            if __name__ == "__main__":
                T[input()]()
        """})
        self.assertEqual(
            [(f["label"], f["steps"]) for f in graph["flows"]],
            [
                ("__main__ (m): a", ["m:__main__", "m:a"]),
                ("__main__ (m): b", ["m:__main__", "m:b"]),
            ],
        )
        self.assertEqual(
            self.steps(
                "Tool().start()",
                """
            class Tool:
                @property
                def handler(self): return print
                def go(self): pass
                def start(self):
                    run = self.handler
                    run()
                    walk = self.go
                    walk()
        """,
            ),
            [("", ["Tool", "Tool.start", "Tool.go"])],
        )


class TestGitignore(AnalyzerTestCase):
    def check(self, ignore, paths, expected):
        self.analyze(dict.fromkeys(paths, ""))
        (self.root / ".gitignore").write_bytes(ignore.encode("utf-8"))
        graph = analyze_repo(self.root).to_dict()
        self.assertEqual(sorted(m["path"] for m in graph["modules"]), sorted(expected))

    def test_patterns(self):
        cases = [
            ("# a.py\n\n   \n", ["a.py"], ["a.py"]),
            ("profiles/\n", ["profiles/a.py", "x/profiles/b.py", "x/c.py"], ["x/c.py"]),
            ("name.py/\n", ["name.py"], ["name.py"]),  # directories only
            ("*.generated.py\n", ["a.generated.py", "x/b.generated.py", "x/c.py"], ["x/c.py"]),
            ("/gen\n", ["gen/a.py", "x/gen/b.py"], ["x/gen/b.py"]),
            ("x/gen\n", ["x/gen/a.py", "y/x/gen/b.py"], ["y/x/gen/b.py"]),
            ("x/*.py\n", ["x/a.py", "x/y/b.py"], ["x/y/b.py"]),
            ("**/gen/a.py\n", ["gen/a.py", "x/y/gen/a.py", "gen/b.py"], ["gen/b.py"]),
            ("x/**/a.py\n", ["x/a.py", "x/y/z/a.py", "a.py"], ["a.py"]),
            ("x/**\n!x/keep.py\n", ["x/a.py", "x/keep.py"], ["x/keep.py"]),
            ("?.py\n[^x]2.py\n", ["a.py", "a2.py", "x2.py"], ["x2.py"]),
            ("a.py  \r\nb.py\r\n", ["a.py", "b.py", "c.py"], ["c.py"]),
            ("\ufeffa.py\n\\#b.py\n", ["a.py", "#b.py", "c.py"], ["c.py"]),
        ]
        for ignore, paths, expected in cases:
            with self.subTest(ignore=ignore):
                self.check(ignore, paths, expected)

    def test_negation_applies_in_order(self):
        paths = ["a.py", "keep.py"]
        self.check("*.py\n!keep.py\n", paths, ["keep.py"])
        self.check("!keep.py\n*.py\n", paths, [])
        # As in git, a file cannot be included again below an ignored directory.
        self.check("x/\n!keep.py\n", ["x/keep.py", "keep.py"], ["keep.py"])

    def test_default_skips_stay_active(self):
        self.check("!venv/\n!node_modules/\n", ["venv/a.py", "node_modules/b.py", "c.py"], ["c.py"])

    def test_nested_gitignore_files(self):
        graph = self.analyze(
            {
                ".gitignore": "*.py\n",
                "drop.py": "",
                "x/.gitignore": "!keep.py\n",
                "x/drop.py": "",
                "x/keep.py": "",
                "y/.gitignore": "ignored.py\n",
                "y/ignored.py": "",
            }
        )
        self.assertEqual([m["path"] for m in graph["modules"]], ["x/keep.py"])
        # A nested .gitignore does not affect sibling directories.
        graph2 = self.analyze(
            {
                "x/.gitignore": "*.py\n",
                "x/a.py": "",
                "y/b.py": "",
            }
        )
        self.assertEqual([m["path"] for m in graph2["modules"]], ["y/b.py"])

    def test_pathological_pattern_is_fast(self):
        self.check("*a" * 60 + "b\n" + "**/" * 60 + "b\n", ["a" * 100 + ".py"], ["a" * 100 + ".py"])


class TestRobustness(AnalyzerTestCase):
    def test_code_nested_deeper_than_python_recurses(self):
        nots, attributes = "not " * 3000, ".b" * 4000
        graph = self.analyze(
            {
                "guard.py": f"def f(): pass\nif {nots}__name__ == '__main__':\n    f()\n",
                "typing_only.py": f"if {nots}TYPE_CHECKING:\n    import guard\n",
                "twice.py": f"x = a{attributes}()\nx = a{attributes}()\n",
                "route.py": "@app.route(" + "+".join(["a"] * 4000) + ")\ndef f(): pass\n",
            }
        )
        # Before Python 3.14, the parser itself refuses such files.
        unreadable = {error["path"] for error in graph["parse_errors"]}
        self.assertIn(unreadable, (set(), {m["path"] for m in graph["modules"]}))
        self.assertEqual(set(self.flows(graph)), set() if unreadable else {"GET <…>"})

    def test_syntax_errors_are_recorded(self):
        graph = self.analyze({"bad.py": "def (:", "good.py": "import bad"})
        self.assertEqual([e["path"] for e in graph["parse_errors"]], ["bad.py"])
        self.assertIn("SyntaxError", graph["parse_errors"][0]["error"])
        self.assertEqual(self.edges(graph), [("good", "bad")])

    def test_lines_of_each_file(self):
        self.analyze({"empty.py": "", "bad.py": "def (:\n\n", "open.py": "a = 1\nb = 2"})
        (self.root / "crlf.py").write_bytes(b"a = 1\r\n\r\nb = '\x0c'\r\n")
        graph = analyze_repo(self.root).to_dict()
        self.assertEqual(
            {m["path"]: m["lines"] for m in graph["modules"]},
            {"empty.py": 0, "bad.py": 2, "open.py": 2, "crlf.py": 3},
        )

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
