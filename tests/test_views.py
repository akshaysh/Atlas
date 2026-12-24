import json
import tempfile
import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

from repo_atlas.analysis.analyzer import analyze_repo
from repo_atlas.analysis.models import Flow, Module, RepoGraph
from repo_atlas.analysis.system_map import build_map
from repo_atlas.analysis.views import RouteStep, build_atlas_views
from repo_atlas.project.brief import AtlasBrief
from tests.helpers import write_files

FULL = AtlasBrief(scope="full-repo")

DEMO = {
    "src/pkg/__init__.py": '"""The demo."""\n',
    "src/pkg/cli.py": (
        '"""Command line."""\nfrom pkg.core import run\nfrom pkg.store import disk\n'
        "def main():\n    run.go()\n    disk.save()\n"
    ),
    "src/pkg/core/__init__.py": "",
    "src/pkg/core/run.py": (
        '"""Runs things."""\nfrom pkg.store import disk\nfrom pkg.core import plan\n'
        "def go():\n    disk.save()\n    plan.make()\n"
    ),
    "src/pkg/core/plan.py": "from pkg.core import run\ndef make(): pass\n",
    "src/pkg/core/plugin.py": "VALUE = 1\n",
    "src/pkg/store/__init__.py": "",
    "src/pkg/store/disk.py": (
        "def save():\n    from pkg.core import plan\n    plan.make()\n" + "\n" * 397
    ),
    "src/pkg/store/broken.py": "def oops(:\n",
    "tests/test_run.py": (
        "from pkg import cli\nfrom pkg.core import run, plan\nfrom pkg.store import disk\n"
        "if __name__ == '__main__':\n    cli.main()\n"
    ),
    "tests/bad.py": "def oops(:\n",
    "tests/a.py": "import b\n",
    "tests/b.py": "import a\n",
    "docs/build.py": "from pkg import cli\nif __name__ == '__main__':\n    cli.main()\n",
}


def analyze(test, files):
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    write_files(Path(tmp.name), files)
    return analyze_repo(Path(tmp.name))


def paths(entries):
    return [entry["path"] for entry in entries]


class TestModuleDoc(unittest.TestCase):
    def test_first_line_of_the_docstring(self):
        cases = {
            "plain": ('"""One line."""', "One line."),
            "later": ('"""\n\n   Some \t  text \n\nMore.\n"""', "Some text"),
            "long": (f'"""{"x" * 121}"""', "x" * 120),
            "cut_at_a_space": (f'"""{"x" * 119} yy"""', "x" * 119),
            "escapes": ('"""a\\ud800b\\x1bc"""', "a b c"),
            "blank": ('"""  \n """', ""),
            "comment": ("# Not a docstring\nx = 1", ""),
            "function": ('def f():\n    """Of f."""', ""),
            "empty": ("", ""),
            "broken": ('"""Text."""\ndef (', ""),
        }
        graph = analyze(self, {f"{name}.py": text for name, (text, _) in cases.items()})
        self.assertEqual(
            {module.name: module.doc for module in graph.modules},
            {name: doc for name, (_, doc) in cases.items()},
        )
        self.assertEqual(
            {m["name"]: m["doc"] for m in graph.to_dict()["modules"]},
            {name: doc for name, (_, doc) in cases.items()},
        )

    def test_default(self):
        self.assertEqual(Module("a", "a.py", "", "other").doc, "")


class ViewsTestCase(unittest.TestCase):
    def setUp(self):
        self.graph = analyze(self, DEMO)
        self.map = build_map(self.graph)

    def views(self, **options):
        return build_atlas_views(self.graph, self.map, **options)


class TestFacts(ViewsTestCase):
    def test_facts_are_those_of_the_map(self):
        facts = self.views().facts
        self.assertEqual((facts.areas, facts.files, facts.tangles), (3, 8, 1))
        self.assertEqual(facts.lines, sum(area.line_count for area in self.map.areas))
        self.assertEqual((facts.parse_errors, facts.scope), (1, "package"))

    def test_full_repo_counts_all_parse_errors(self):
        facts = self.views(brief=FULL).facts
        self.assertEqual((facts.files, facts.parse_errors, facts.scope), (8, 2, "full-repo"))

    def test_to_dict_is_fresh_json(self):
        views = self.views(story={"main_route": [{"label": "Go"}]})
        data = views.to_dict()
        self.assertEqual(json.loads(json.dumps(data)), data)
        self.assertEqual(list(data), ["facts", "main_route", "areas", "health", "index"])
        data["areas"][0]["files"][0]["path"] = "changed"
        self.assertNotEqual(views.to_dict(), data)
        with self.assertRaises(FrozenInstanceError):
            views.facts = None


class TestMainRoute(ViewsTestCase):
    def test_automatic_route_names_only_areas(self):
        route = self.views().main_route
        self.assertEqual(route.source, "automatic")
        self.assertEqual(route.entrypoints, ("main() (pkg.cli)",))
        self.assertEqual(route.selected, "main() (pkg.cli)")
        self.assertEqual(
            route.steps, tuple(RouteStep(name) for name in ("Entry points", "core", "store"))
        )

    def test_tests_and_docs_only_in_the_full_repo(self):
        for scope in ("package", "area:core"):
            with self.subTest(scope):
                self.assertEqual(
                    len(self.views(brief=AtlasBrief(scope=scope)).main_route.entrypoints), 1
                )
        self.assertCountEqual(
            self.views(brief=FULL).main_route.entrypoints,
            ["main() (pkg.cli)", "__main__ (docs.build)", "__main__ (tests.test_run)"],
        )

    def test_selects_the_entrypoint_that_reaches_most_areas(self):
        flows = (
            Flow("http_route", "GET /", "pkg.core.run", "pkg.core.run:a"),
            Flow(
                "http_route",
                "GET /",
                "pkg.core.run",
                "pkg.core.run:b",
                ("pkg.core.run:b", "other:x", "pkg.store.disk:save", "pkg.core.plan:c"),
            ),
        )
        self.graph = replace(self.graph, flows=flows)
        route = self.views().main_route
        self.assertEqual(route.entrypoints, ("GET / (pkg.core.run:a)", "GET / (pkg.core.run:b)"))
        self.assertEqual(route.selected, route.entrypoints[1])
        self.assertEqual([step.label for step in route.steps], ["core", "store"])

    def test_no_entrypoint(self):
        self.graph = replace(
            self.graph,
            flows=tuple(flow for flow in self.graph.flows if flow.module == "tests.test_run"),
        )
        route = self.views().main_route
        self.assertEqual((route.entrypoints, route.selected, route.steps), ((), "", ()))
        self.assertIn("No entrypoint", route.note)

    def test_story_steps(self):
        steps = [
            {"label": "Check", "detail": "Is it valid?", "stop": "Refused"},
            {"label": "Build", "loop": "Check"},
        ]
        route = self.views(story={"subject": "Demo", "main_route": steps}).main_route
        self.assertEqual((route.source, route.selected), ("story", ""))
        self.assertEqual(
            route.steps,
            (RouteStep("Check", "Is it valid?", "Refused"), RouteStep("Build", loop_to="Check")),
        )

    def test_story_is_capped_at_eight_steps(self):
        for count in (8, 9):
            route = self.views(
                story={"main_route": [{"label": f"Step {n}"} for n in range(count)]}
            ).main_route
            self.assertEqual([s.label for s in route.steps], [f"Step {n}" for n in range(8)])
            self.assertEqual("first 8 of 9" in route.note, count == 9)

    def test_story_without_steps_is_automatic(self):
        for story in ({}, {"main_route": []}, {"main_route": None}, {"sentence": "Hi"}):
            with self.subTest(story):
                self.assertEqual(self.views(story=story), self.views())

    def test_invalid_story(self):
        for route in (
            "Go",
            {"label": "Go"},
            ["Go"],
            [{}],
            [{"label": " "}],
            [{"label": 1}],
            [{"label": "Go", "stop": 1}],
            [{"label": "Go", "other": "x"}],
        ):
            with self.subTest(route), self.assertRaisesRegex(ValueError, "main_route"):
                self.views(story={"main_route": route})


class TestAreas(ViewsTestCase):
    def test_areas(self):
        areas = {area.name: area for area in self.views().areas}
        self.assertEqual(list(areas), [area.name for area in self.map.areas])
        core = areas["core"]
        self.assertEqual(core.callers, (("Entry points", 1), ("store", 1)))
        self.assertEqual(core.dependencies, (("store", 1),))
        self.assertEqual(areas["Entry points"].callers, ())
        self.assertEqual(
            areas["Entry points"].files,
            ({"path": "src/pkg/cli.py", "lines": 6, "doc": "Command line."},),
        )
        for area in areas.values():
            self.assertEqual(len(area.files), area.file_count)
            self.assertEqual(sum(file["lines"] for file in area.files), area.line_count)

    def test_areas_and_roles_from_files(self):
        story = {"subject": "Any title", "areas": [{"name": "Work", "role": "Does it"}]}
        self.map = build_map(
            self.graph,
            story=story,
            areas={
                "scope": "pkg",
                "areas": [
                    {"name": "Rest", "paths": ["cli.py", "store/", "core/"]},
                    {"name": "Work", "paths": ["core/run.py"]},
                ],
            },
        )
        views = self.views()
        rest, work = views.areas
        self.assertEqual((work.role, paths(work.files)), ("Does it", ["src/pkg/core/run.py"]))
        self.assertNotIn("src/pkg/core/run.py", paths(rest.files))
        self.assertEqual(views.main_route.steps, (RouteStep("Rest"), RouteStep("Work", "Does it")))


class TestScope(ViewsTestCase):
    def located(self):
        return {row.path for row in self.views().index if row.area}

    def test_a_scope_that_is_not_the_automatic_one(self):
        for scope, where in (("tests", "tests/"), ("src/pkg/core", "src/pkg/core/"), (".", "")):
            with self.subTest(scope):
                files = [p.removeprefix(where) for p in DEMO if p.startswith(where)]
                self.map = build_map(
                    self.graph, areas={"scope": scope, "areas": [{"name": "All", "paths": files}]}
                )
                self.assertEqual(self.located(), {where + file for file in files})

    def test_files_without_a_package(self):
        self.graph = analyze(self, {"a.py": "", "b.py": "import a", "test_a.py": "import a"})
        self.map = build_map(self.graph)
        self.assertEqual(self.located(), {"a.py", "b.py"})

    def test_twins_are_told_apart_by_their_imports(self):
        self.graph = analyze(
            self,
            {
                "one/a.py": "import os",
                "one/b.py": "import os",
                "two/a.py": "import os",
                "two/b.py": "from two import a",
            },
        )
        self.map = build_map(
            self.graph,
            story={"subject": "X"},
            areas={
                "scope": "two",
                "areas": [{"name": "A", "paths": ["a.py"]}, {"name": "B", "paths": ["b.py"]}],
            },
        )
        self.assertEqual(self.located(), {"two/a.py", "two/b.py"})

    def test_identical_twins(self):
        twin = {"__init__.py": "", "a.py": "from . import b", "b.py": "x = 1"}
        self.graph = analyze(
            self,
            {f"{top}/pkg/{name}": text for top in ("one", "two") for name, text in twin.items()},
        )
        self.map = build_map(
            self.graph,
            areas={
                "scope": "two/pkg",
                "areas": [{"name": "A", "paths": ["a.py"]}, {"name": "B", "paths": ["b.py"]}],
            },
        )
        self.assertEqual(self.located(), {"two/pkg/a.py", "two/pkg/b.py"})

    def test_empty_graph(self):
        self.graph = RepoGraph("C:/work/demo")
        self.map = build_map(self.graph)
        views = self.views()
        self.assertEqual((views.facts.areas, views.areas, views.index), (0, (), ()))

    def test_map_of_another_graph(self):
        self.graph = analyze(self, {"pkg/__init__.py": "", "pkg/cli.py": ""})
        with self.assertRaisesRegex(ValueError, "not built from this graph"):
            self.views()


class TestHealth(ViewsTestCase):
    def test_tangles_and_cycles_are_separate(self):
        health = self.views().health
        self.assertEqual(health.area_tangles, (("core", "store"),))
        # disk.py imports plan lazily inside save(), so only top-level plan <-> run is a cycle.
        self.assertEqual(health.file_cycles, (("pkg.core.plan", "pkg.core.run"),))
        self.assertIn(("tests.a", "tests.b"), self.views(brief=FULL).health.file_cycles)

    def test_unreadable(self):
        unreadable = self.views().health.unreadable
        self.assertEqual(paths(unreadable), ["src/pkg/store/broken.py"])
        self.assertIn("SyntaxError", unreadable[0]["error"])
        self.assertEqual(
            paths(self.views(brief=FULL).health.unreadable),
            ["src/pkg/store/broken.py", "tests/bad.py"],
        )

    def test_large_files(self):
        self.assertEqual(
            self.views().health.large_files,
            ({"path": "src/pkg/store/disk.py", "area": "store", "lines": 400},),
        )
        self.assertEqual(self.views(large_file_threshold=401).health.large_files, ())
        self.assertEqual(
            paths(self.views(large_file_threshold=6).health.large_files),
            ["src/pkg/store/disk.py", "src/pkg/cli.py", "src/pkg/core/run.py"],
        )

    def test_apparently_unused(self):
        health = self.views().health
        self.assertEqual(
            paths(health.apparently_unused),
            [
                "src/pkg/core/__init__.py",
                "src/pkg/core/plugin.py",
                "src/pkg/store/__init__.py",
                "src/pkg/store/broken.py",
            ],
        )
        self.assertIn("dynamic import", health.unused_note)
        self.assertIn("__init__.py", health.unused_note)

    def test_an_imported_initializer_is_not_unused(self):
        self.graph = analyze(
            self,
            {
                "pkg/__init__.py": "",
                "pkg/cli.py": "import pkg.core\nimport pkg.store.disk\n",
                "pkg/core/__init__.py": "",
                "pkg/store/__init__.py": "",
                "pkg/store/disk.py": "",
            },
        )
        self.map = build_map(self.graph)
        unused = paths(self.views().health.apparently_unused)
        self.assertNotIn("pkg/core/__init__.py", unused)
        self.assertIn("pkg/store/__init__.py", unused)

    def test_files_that_run_without_an_import_are_not_unused(self):
        self.graph = analyze(
            self,
            {
                "pkg/__init__.py": "",
                "pkg/__main__.py": "",
                "pkg/wsgi.py": "",
                "pkg/tests/test_x.py": "",
                "pkg/x.py": "",
            },
        )
        self.map = build_map(self.graph)
        self.assertEqual(paths(self.views().health.apparently_unused), ["pkg/x.py"])


class TestIndex(ViewsTestCase):
    def test_every_module_is_listed(self):
        rows = {row.path: row for row in self.views().index}
        self.assertEqual(sorted(rows), sorted(DEMO))
        run = rows["src/pkg/core/run.py"]
        self.assertEqual(
            (run.name, run.area, run.lines, run.doc), ("pkg.core.run", "core", 6, "Runs things.")
        )
        self.assertEqual(run.imports, ("pkg.core.plan", "pkg.store.disk"))
        self.assertEqual(run.imported_by, ("pkg.cli", "pkg.core.plan", "tests.test_run"))
        self.assertEqual(
            {path for path, row in rows.items() if row.is_test_or_doc},
            {path for path in DEMO if path.startswith(("tests/", "docs/"))},
        )
        self.assertEqual(rows["docs/build.py"].area, "")

    def test_tests_and_docs_are_marked(self):
        marked = {"a/tests.py", "conftest.py", "a/b_test.py", "Docs/conf.py", "test/x.py"}
        plain = {"a/docs.py", "a/latest.py", "contest.py", "a/testing.py", "documents/x.py"}
        self.graph = RepoGraph(
            "C:/work/demo",
            tuple(Module(path, path, "", "other") for path in sorted(marked | plain)),
        )
        self.map = build_map(self.graph)
        self.assertEqual({row.path for row in self.views().index if row.is_test_or_doc}, marked)


if __name__ == "__main__":
    unittest.main()
