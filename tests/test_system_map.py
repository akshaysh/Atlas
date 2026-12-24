import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from repo_atlas import system_map  # noqa: E402
from repo_atlas.analyzer import analyze_repo  # noqa: E402
from repo_atlas.models import Dependency, Flow, Module, RepoGraph  # noqa: E402
from repo_atlas.system_map import DETAIL_LEVELS, build_map, load_map_files  # noqa: E402

_EXAMPLES = Path(__file__).resolve().parent / "fixtures"

# Runewright V2 on 23 December 2026, as the analyzer reads it. Each line has a
# file, "*" if a flow starts in it, its number of lines and the files it imports.
RUNEWRIGHT = """
__init__ 6:
__main__* 10: cli
adapters/__init__ 71: adapters/credentials adapters/native adapters/profiles
adapters/codex_review 119: __init__ safety/env
adapters/credentials 291: adapters/process adapters/profiles safety/redact
adapters/native 554: adapters/codex_review adapters/process adapters/profiles safety/detect
    safety/redact
adapters/process 61: checks/process
adapters/profiles 470: adapters/process git_env safety/env
checks/__init__ 42: checks/deterministic checks/diff_guard checks/process checks/secret_gate
checks/acceptance_runner* 48:
checks/deterministic 664: checks/acceptance_runner checks/diff_guard checks/process
    checks/secret_gate contract/approval git_env git_guard safety/env safety/redact
    store/inventory store/records
checks/diff_guard 158:
checks/process* 161:
checks/secret_gate 191: git_env safety/detect safety/redact
cli* 429: __init__ adapters/credentials adapters/profiles checks/deterministic
    contract/approval contract/schema controller/attempts controller/clone controller/loop
    review/runner safety/redact store/records
contract/__init__ 55: contract/approval contract/ids contract/schema
contract/approval 252: contract/ids contract/schema store/records
contract/ids 41:
contract/schema 269:
controller/__init__ 31: controller/attempts controller/clone
controller/attempts 750: adapters/credentials adapters/native adapters/profiles
    contract/approval controller/clone git_env safety/redact store/inventory store/records
controller/clone 274: git_env git_guard store/records
controller/loop 573: adapters/credentials adapters/native adapters/profiles
    checks/deterministic contract/approval controller/attempts controller/clone
    controller/merge review/runner safety/redact store/inventory store/records
controller/merge 52: controller/attempts controller/clone git_env
git_env 37:
git_guard 49:
review/__init__ 49: review/evidence_mcp review/runner review/schema
review/evidence_mcp* 267: git_env safety/redact
review/runner 708: adapters/codex_review adapters/credentials adapters/native adapters/profiles
    checks/deterministic contract/approval contract/schema controller/attempts controller/clone
    git_env review/schema safety/redact store/inventory store/records
review/schema 241: contract/schema
safety/__init__ 41: safety/detect safety/redact
safety/detect 220:
safety/env 24:
safety/redact 220: safety/detect
store/__init__ 31: store/atomic store/records
store/atomic 140:
store/inventory 72: store/records
store/records 154: safety/redact store/atomic
"""


def make_graph(files, *, root="src/pkg/", package="pkg", flows=(), lines=None, extra=()):
    """A graph from {path: imported paths}, with the paths relative to ``root``."""

    def name(path):
        return (root.removeprefix("src/") + path).removesuffix(".py").replace("/", ".")

    return RepoGraph(
        "C:/work/demo",
        modules=(
            *(
                Module(name(p), root + p, package, "other", lines=(lines or {}).get(p, 10))
                for p in files
            ),
            *extra,
        ),
        dependencies=tuple(
            sorted(Dependency(name(s), name(t)) for s, targets in files.items() for t in targets)
        ),
        flows=tuple(Flow("cli_entrypoint", p, name(p), f"{name(p)}:main") for p in flows),
    )


def runewright():
    files, flows, lines = {}, [], {}
    for line in RUNEWRIGHT.strip().replace("\n    ", " ").splitlines():
        head, _, targets = line.partition(":")
        path, count = head.split()
        if path.endswith("*"):
            path = path[:-1]
            flows.append(f"{path}.py")
        files[f"{path}.py"] = [f"{target}.py" for target in targets.split()]
        lines[f"{path}.py"] = int(count)
    return make_graph(
        files,
        root="src/runewright_v2/",
        package="runewright_v2",
        flows=flows,
        lines=lines,
        extra=(Module("tests.test_x", "tests/test_x.py", "tests", "other"),),
    )


def example(name):
    return json.loads((_EXAMPLES / name).read_text(encoding="utf-8"))


def spec(*areas, **extra):
    """An areas file: each area is (name, paths) or (name, paths, foundation)."""
    return {
        "scope": "pkg",
        "areas": [dict(zip(("name", "paths", "foundation"), area, strict=False)) for area in areas],
        **extra,
    }


def by_name(data):
    return {area["name"]: area for area in data["areas"]}


def listed(area):
    return [file["path"] for file in area["files"]]


def bands(data):
    return [(band["name"], band["areas"]) for band in data["bands"]]


def drawn(data):
    return {(c["source"], c["target"]) for c in data["connections"] if c["drawn"]}


class TestRunewright(unittest.TestCase):
    def setUp(self):
        self.graph = runewright()
        self.inputs = {"areas": example("areas.json"), "story": example("story.json")}

    def test_the_numbers_of_the_example(self):
        data = build_map(self.graph, **self.inputs).to_dict()
        areas = by_name(data)
        self.assertEqual(len(areas), 8)
        self.assertEqual(data["tangles"], [["Run loop", "Vendor review"]])
        imports = data["connections"]
        self.assertEqual(sum(c["imports"] for c in imports), 67)
        self.assertEqual(
            sum(c["imports"] for c in imports if c["target"] in data["foundations"]), 36
        )
        self.assertEqual(sum(c["imports"] for c in imports if c["drawn"]), 25)
        self.assertEqual(areas["Record store"]["used_by"], 5)
        self.assertEqual(areas["Safety guards"]["used_by"], 6)
        self.assertEqual(areas["Run loop"]["file_count"], 5)
        self.assertEqual(areas["Run loop"]["line_count"], 1680)
        self.assertEqual(data["left_out"], {"files": 2})  # the test, and the root __init__

    def test_the_words_of_the_story(self):
        data = build_map(self.graph, **self.inputs).to_dict()
        self.assertEqual(data["title"], "Runewright V2")
        self.assertTrue(data["sentence"].startswith("Takes one approved work item"))
        self.assertEqual(data["focus"], "Run loop")
        self.assertEqual(
            bands(data),
            [
                ("Entry", ["Command line"]),
                ("The loop", ["Run loop", "Vendor review"]),
                ("The work", ["Work contract", "AI vendor adapters", "Independent checks"]),
                ("Foundations", ["Record store", "Safety guards"]),
            ],
        )
        self.assertEqual(data["bands"][0]["note"], "Where a run starts")
        self.assertEqual(data["foundations"], ["Record store", "Safety guards"])
        self.assertEqual(by_name(data)["Command line"]["role"], "Starts, resumes and repairs runs")

    def test_shape(self):
        data = build_map(self.graph, **self.inputs, detail="standard").to_dict()
        self.assertEqual(json.loads(json.dumps(data)), data)
        self.assertEqual(
            list(data),
            [
                "title",
                "sentence",
                "detail",
                "focus",
                "tangles",
                "bands",
                "foundations",
                "areas",
                "connections",
                "left_out",
            ],
        )
        self.assertEqual(set(data["bands"][0]), {"name", "note", "areas"})
        self.assertEqual(
            set(data["areas"][0]),
            {"name", "role", "paths", "file_count", "line_count", "files", "more", "used_by"},
        )
        self.assertEqual(set(data["areas"][0]["files"][0]), {"path", "lines"})
        self.assertEqual(set(data["connections"][0]), {"source", "target", "imports", "drawn"})

    def test_levels_change_only_the_files(self):
        self.assertEqual(DETAIL_LEVELS, ("overview", "standard"))
        maps = [
            build_map(self.graph, **self.inputs, detail=level).to_dict() for level in DETAIL_LEVELS
        ]
        self.assertEqual({len(a["files"]) + a["more"] for a in maps[0]["areas"]}, {0})
        for area in maps[1]["areas"]:
            self.assertLessEqual(len(area["files"]), 5)
        run_loop = by_name(maps[1])["Run loop"]
        self.assertEqual(
            listed(run_loop),
            [  # merge.py is used by its own area only
                "controller/attempts.py",
                "controller/clone.py",
                "controller/loop.py",
            ],
        )
        self.assertEqual(run_loop["more"], 1)
        for data in maps:
            del data["detail"]
            for area in data["areas"]:
                del area["files"], area["more"]
        self.assertEqual(maps[0], maps[1])

    def test_expand_opens_the_named_area_only(self):
        for level in DETAIL_LEVELS:
            plain = by_name(build_map(self.graph, **self.inputs, detail=level).to_dict())
            opened = by_name(
                build_map(self.graph, **self.inputs, detail=level, expand=["Run loop"]).to_dict()
            )
            area = opened.pop("Run loop")
            del plain["Run loop"]
            self.assertEqual(plain, opened)
            self.assertEqual(
                sorted(listed(area)),
                [f"controller/{name}.py" for name in ("attempts", "clone", "loop", "merge")],
            )
            self.assertEqual(area["more"], 0)

    def test_imports_add_up_with_any_grouping(self):
        for inputs in (self.inputs, {"areas": self.inputs["areas"]}, {}):
            data = build_map(self.graph, **inputs).to_dict()
            self.assertLessEqual(len(data["areas"]), 9)
            place = {}
            for module in self.graph.modules:
                path = module.path.removeprefix("src/runewright_v2/")
                for area in data["areas"]:
                    if any(
                        path == p or p.endswith("/") and path.startswith(p) for p in area["paths"]
                    ):
                        place[module.name] = area["name"]
            expected = sum(
                1
                for d in self.graph.dependencies
                if d.source in place and d.target in place and place[d.source] != place[d.target]
            )
            self.assertEqual(sum(c["imports"] for c in data["connections"]), expected)
            self.assertEqual(
                sum(a["file_count"] for a in data["areas"]) + data["left_out"]["files"],
                len(self.graph.modules),
            )
            again = build_map(runewright(), **inputs).to_dict()
            self.assertEqual(json.dumps(data), json.dumps(again))


class TestAutomaticGrouping(unittest.TestCase):
    def map_of(self, files, **kwargs):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "demo")
            root.mkdir()
            for relative, text in files.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            return build_map(analyze_repo(root), **kwargs).to_dict()

    def test_package_with_subfolders(self):
        data = self.map_of(
            {
                "src/pkg/__init__.py": "",
                "src/pkg/cli.py": "from pkg.web import views",
                "src/pkg/util.py": "",
                "src/pkg/web/__init__.py": "",
                "src/pkg/web/views.py": "from pkg import util\nfrom pkg.db import store",
                "src/pkg/db/store.py": "",
                "tests/test_a.py": "",
                "tests/test_b.py": "",
            }
        )
        self.assertEqual(data["title"], "pkg")
        self.assertEqual(
            {a["name"]: a["paths"] for a in data["areas"]},
            {
                "Entry points": ["cli.py"],
                "db": ["db/"],
                "web": ["web/"],
                "Shared files": ["util.py"],
            },
        )
        self.assertEqual(
            bands(data),
            [
                ("Entry", ["Entry points"]),
                ("Level 2", ["web"]),
                ("Level 3", ["db", "Shared files"]),
            ],
        )
        self.assertEqual(data["left_out"], {"files": 3})
        self.assertEqual((data["sentence"], data["focus"]), ("", None))
        self.assertEqual({a["role"] for a in data["areas"]}, {""})

    def test_flat_package(self):
        data = self.map_of(
            {
                "pkg/__init__.py": "",
                "pkg/__main__.py": "from pkg import a",
                "pkg/main.py": "",
                "pkg/a.py": "",
                "pkg/b.py": "",
            }
        )
        self.assertEqual(
            {a["name"]: a["paths"] for a in data["areas"]},
            {"Entry points": ["__main__.py", "main.py"], "a.py": ["a.py"], "b.py": ["b.py"]},
        )

    def test_loose_scripts(self):
        files = {"a.py": "import b", "b.py": "", "test_a.py": "", "tests/test_b.py": ""}
        data = self.map_of(files)
        self.assertEqual((data["title"], list(by_name(data))), ("demo", ["a.py", "b.py"]))
        self.assertEqual(data["left_out"], {"files": 2})
        data = self.map_of({f"src/{path}": text for path, text in files.items()})
        self.assertEqual(list(by_name(data)), ["a.py", "b.py"])

    def test_nothing_to_map(self):
        cases = (({}, 0), ({"tests/test_a.py": ""}, 1), ({"pkg/__init__.py": ""}, 1))
        for files, left_out in cases:
            data = self.map_of(files, detail="standard")
            self.assertEqual((data["areas"], data["bands"], data["connections"]), ([], [], []))
            self.assertEqual(data["left_out"], {"files": left_out})

    def test_scope_is_the_largest_package_that_is_not_tests(self):
        graph = make_graph(
            {"a.py": (), "b.py": ()},
            extra=[Module(f"tests.t{i}", f"tests/t{i}.py", "tests", "other") for i in range(5)]
            + [
                Module(f"tests.x.fix.t{i}", f"tests/x/fix/t{i}.py", "fix", "other")
                for i in range(5)
            ]
            + [Module("aaa.x", "aaa/x.py", "aaa", "other")],
        )
        self.assertEqual(build_map(graph).title, "pkg")

    def test_more_than_nine_areas_are_joined(self):
        files = {f"m{i:02}.py": () for i in range(12)} | {"cli.py": ()}
        lines = {f"m{i:02}.py": 100 + i for i in range(12)} | {"cli.py": 1}
        data = build_map(make_graph(files, lines=lines)).to_dict()
        self.assertEqual(
            list(by_name(data)), ["Entry points", *(f"m{i:02}.py" for i in range(5, 12)), "Other"]
        )
        self.assertEqual(by_name(data)["Other"]["paths"], [f"m{i:02}.py" for i in range(5)])
        self.assertEqual(by_name(data)["Other"]["line_count"], 510)

    def test_folders_named_like_a_joined_area(self):
        files = {f"{name}/x.py": () for name in ("Other", "Shared files", *"abcdefgh")}
        data = build_map(make_graph({**files, "loose.py": ()})).to_dict()
        self.assertEqual(len(by_name(data)), len(data["areas"]))
        self.assertEqual(len(data["areas"]), 9)

    def test_foundations_need_four_areas_and_two_thirds(self):
        files = {"a.py": ["base.py"], "b.py": ["base.py"], "base.py": ()}
        self.assertEqual(build_map(make_graph(files)).foundations, ())
        graph = make_graph({**files, "c.py": ["b.py"]})
        self.assertEqual(build_map(graph).foundations, ("base.py",))
        graph = make_graph({**files, "c.py": (), "d.py": ()})
        self.assertEqual(build_map(graph).foundations, ())

    def test_a_dense_repository_keeps_its_subsystems_out_of_the_foundations(self):
        # As in Runewright V1: nearly every area is used by at least six of the others.
        busy = ("crucible", "forge", "runes", "scribe", "wrights")
        files = {
            "cli.py": [f"{name}/x.py" for name in (*busy, "models", "lens")],
            "models/x.py": ["lens/x.py"],
            "lens/x.py": (),
        }
        for name in busy:
            files[f"{name}/x.py"] = [
                f"{other}/x.py" for other in (*busy, "models", "lens") if other != name
            ]
        for paths in (files, {**files, "util/x.py": [f"{name}/x.py" for name in busy]}):
            with self.subTest(areas=len(paths)):
                result = build_map(make_graph(paths))
                self.assertEqual(result.foundations, ("lens", "models"))
                self.assertTrue(drawn(result.to_dict()))

    def test_at_most_a_third_and_three_foundations(self):
        for tops, leaves, expected in ((6, 3, 3), (4, 5, 3), (4, 2, 2), (3, 2, 1)):
            low = [f"low{i}.py" for i in range(leaves)]
            files = {**{f"top{i}.py": low for i in range(tops)}, **dict.fromkeys(low, ())}
            with self.subTest(tops=tops, leaves=leaves):
                found = build_map(make_graph(files)).foundations
                share = 3 * tops >= 2 * (tops + leaves - 1)
                self.assertEqual(found, tuple(low[:expected]) if share else ())

    def test_the_orchestrator_and_the_entry_points_are_no_foundations(self):
        names = [f"{letter}.py" for letter in "abcdef"]
        files = {name: ["main.py", "hub.py", "base.py"] for name in names}
        files |= {"main.py": ["hub.py"], "hub.py": [*names, "base.py"], "base.py": ()}
        self.assertEqual(build_map(make_graph(files)).foundations, ("base.py",))

    def test_an_areas_file_may_name_more_foundations(self):
        graph = make_graph({f"{letter}.py": () for letter in "abcde"})
        areas = spec(*((letter, [f"{letter}.py"], letter != "a") for letter in "abcde"))
        self.assertEqual(build_map(graph, areas=areas).foundations, tuple("bcde"))


class TestLayout(unittest.TestCase):
    def test_tangle_through_others_but_not_through_foundations(self):
        graph = make_graph(
            {
                "a.py": ["b.py"],
                "b.py": ["c.py"],
                "c.py": ["a.py", "low.py"],
                "top.py": ["a.py"],
                "end.py": ["low.py"],
                "low.py": ["end.py"],
            }
        )
        names = ("top", "a", "b", "c", "end")
        areas = spec(*((n, [f"{n}.py"]) for n in names), ("low", ["low.py"], True))
        data = build_map(graph, areas=areas).to_dict()
        self.assertEqual(data["tangles"], [["a", "b", "c"]])
        self.assertEqual(bands(data), [("Entry", ["top", "end"]), ("Level 2", ["a", "b", "c"])])
        # c to a is not between neighbours, and nothing is drawn into a foundation.
        self.assertEqual(drawn(data), {("top", "a"), ("a", "b"), ("b", "c")})
        self.assertIsNone(data["focus"])

    def test_an_area_is_below_the_lowest_that_uses_it(self):
        graph = make_graph({"a.py": ["b.py", "c.py"], "b.py": ["c.py"], "c.py": ()})
        data = build_map(graph).to_dict()
        self.assertEqual(
            bands(data), [("Entry", ["a.py"]), ("Level 2", ["b.py"]), ("Level 3", ["c.py"])]
        )
        self.assertEqual(drawn(data), {("a.py", "b.py"), ("b.py", "c.py")})
        self.assertEqual(len(data["connections"]), 3)

    def test_long_band_continues_and_keeps_tangles_together(self):
        graph = make_graph(
            {
                "a.py": ["f.py"],
                "b.py": (),
                "c.py": (),
                "d.py": ["e.py"],
                "e.py": ["d.py"],
                "f.py": (),
            }
        )
        areas = spec(*((n, [f"{n}.py"]) for n in "abcdef"))
        story = {
            "bands": [{"id": "x", "name": "All"}],
            "areas": [{"name": n, "band": "x"} for n in "abcdef"],
        }
        result = build_map(graph, areas=areas, story=story)
        self.assertEqual(result.bands[0].rows, (("a", "b", "c", "f"), ("d", "e")))
        self.assertEqual(bands(result.to_dict()), [("All", ["a", "b", "c", "f", "d", "e"])])
        self.assertEqual(drawn(result.to_dict()), {("d", "e"), ("e", "d")})

    def test_tangle_longer_than_a_row(self):
        graph = make_graph({f"{a}.py": [f"{b}.py"] for a, b in zip("abcde", "bcdea", strict=False)})
        result = build_map(graph)
        names = tuple(f"{letter}.py" for letter in "abcde")
        self.assertEqual(result.tangles, (names,))
        self.assertEqual(result.bands[0].rows, (names[:4], names[4:]))

    def test_foundation_in_a_shared_story_band_stands_at_the_bottom(self):
        graph = make_graph({"a.py": ["b.py"], "b.py": (), "c.py": ()})
        areas = spec(("a", ["a.py"]), ("b", ["b.py"], True), ("c", ["c.py"]))
        story = {
            "bands": [{"id": "x", "name": "All"}, {"id": "y", "name": "Unused"}],
            "areas": [{"name": n, "band": "x"} for n in "abc"],
        }
        data = build_map(graph, areas=areas, story=story).to_dict()
        self.assertEqual(bands(data), [("All", ["a", "c"])])
        self.assertEqual(data["foundations"], ["b"])
        self.assertEqual(drawn(data), set())


class TestDetail(unittest.TestCase):
    def setUp(self):
        used = [f"big/f{i}.py" for i in range(7)]
        self.graph = make_graph(
            {
                "one.py": used,
                "two.py": ["big/f6.py"],
                **dict.fromkeys(used, ()),
                "big/__init__.py": (),
                "big/run.py": (),
                "big/quiet.py": (),
            },
            flows=["big/run.py"],
        )
        self.areas = spec(("One", ["one.py"]), ("Two", ["two.py"]), ("Big", ["big/"]))

    def big(self, **kwargs):
        return by_name(build_map(self.graph, areas=self.areas, **kwargs).to_dict())["Big"]

    def test_order_and_limit(self):
        area = self.big(detail="standard")
        self.assertEqual(listed(area), [f"big/f{i}.py" for i in (6, 0, 1, 2, 3)])
        self.assertEqual((area["more"], area["file_count"]), (4, 10))

    def test_files_in_show_are_never_cut(self):
        show = ["big/quiet.py", "big/run.py"]
        area = self.big(detail="standard", story={"show": show})
        self.assertEqual(
            listed(area), ["big/f6.py", "big/f0.py", "big/f1.py", "big/quiet.py", "big/run.py"]
        )
        show += [f"big/f{i}.py" for i in range(5)]
        area = self.big(detail="standard", story={"show": show})
        self.assertEqual(sorted(listed(area)), sorted(show))
        self.assertEqual(area["more"], 2)
        area = self.big(story={"show": show})
        self.assertEqual((area["files"], area["more"]), ([], 0))

    def test_package_files_are_never_listed(self):
        for kwargs in ({"expand": ["Big"]}, {"story": {"show": ["big/__init__.py"]}}):
            area = self.big(detail="standard", **kwargs)
            self.assertNotIn("big/__init__.py", listed(area))
            self.assertEqual(len(area["files"]) + area["more"], 9)

    def test_a_level_is_one_entry_of_the_table(self):
        with mock.patch.dict(system_map._LEVELS, {"full": system_map._Level(False, None)}):
            self.assertEqual(len(self.big(detail="full")["files"]), 9)

    def test_unknown_level_or_area_names_the_valid_ones(self):
        with self.assertRaisesRegex(ValueError, "'full'.*overview, standard"):
            self.big(detail="full")
        with self.assertRaisesRegex(ValueError, "'Tow'.*One, Two, Big"):
            self.big(expand=["Tow"])

    def test_invalid_expand_is_a_value_error(self):
        for expand, cause in (
            (None, "None"),
            (5, "5"),
            ([[]], r"\[\]"),
            ([{}], r"\{\}"),
            ([None], "None"),
            (["Big", 1], "1"),
            ("Tow", "'Tow'"),
        ):
            with (
                self.subTest(expand=expand),
                self.assertRaisesRegex(ValueError, f"expand.*{cause}.*valid: One, Two, Big"),
            ):
                self.big(expand=expand)

    def test_expand_takes_one_name_or_any_iterable_of_names(self):
        for expand in ("Big", ("Big", "Big"), {"Big"}, iter(["Big"])):
            with self.subTest(expand=expand):
                self.assertEqual(len(self.big(expand=expand)["files"]), 9)


class TestInvalidFiles(unittest.TestCase):
    def setUp(self):
        self.graph = make_graph({"__init__.py": (), "a.py": (), "sub/b.py": (), "sub/c.py": ()})
        self.areas = spec(("A", ["a.py"]), ("Sub", ["sub/"]))

    def test_longest_path_wins(self):
        areas = spec(("A", ["a.py", "sub/b.py"]), ("Sub", ["sub/"]))
        data = by_name(build_map(self.graph, areas=areas).to_dict())
        self.assertEqual((data["A"]["file_count"], data["Sub"]["file_count"]), (2, 1))

    def test_scopes(self):
        inner = [{"name": "All", "paths": ["b.py", "c.py"]}]
        for scope in ("src/pkg/sub", "src/pkg/sub/"):
            result = build_map(self.graph, areas={"scope": scope, "areas": inner})
            self.assertEqual((result.title, result.left_out_files), ("sub", 2))
        whole = [{"name": "All", "paths": ["src/"]}]
        self.assertEqual(build_map(self.graph, areas={"scope": ".", "areas": whole}).title, "demo")

    def test_scope_with_two_packages_of_one_name(self):
        graph = RepoGraph(
            "r",
            modules=tuple(
                Module(f"{d}.app.x", f"{d}/app/x.py", "app", "other") for d in ("one", "two")
            ),
        )
        items = [{"name": "X", "paths": ["x.py"]}]
        with self.assertRaisesRegex(ValueError, "one/app, two/app"):
            build_map(graph, areas={"scope": "app", "areas": items})
        self.assertEqual(build_map(graph, areas={"scope": "two/app", "areas": items}).title, "app")

    def test_invalid_areas(self):
        many = [(f"A{i}", ["a.py"]) for i in range(10)]
        cases = [
            ([], "atlas-areas"),
            ({}, "scope"),
            ({**self.areas, "scope": "nope"}, "'nope'"),
            ({**self.areas, "scope": "../pkg"}, "'../pkg'"),
            ({**self.areas, "scope": "/"}, "'/'"),
            ({**self.areas, "x": 1}, "'x'"),
            ({"scope": "pkg"}, "areas in"),
            ({"scope": "pkg", "areas": ["A"]}, "area 1"),
            (spec(("A", ["a.py"])), "'sub/b.py' is in no area"),
            (spec(("A", ["a.py", "gone.py"]), ("Sub", ["sub/"])), "'gone.py'"),
            (spec(("A", ["a.py"]), ("Sub", ["sub"])), "'sub'"),
            (spec(("A", ["a.py"]), ("Sub", ["sub/", "a.py"])), "'a.py'.*'A'.*'Sub'"),
            (
                spec(("A", ["a.py"]), ("Sub", ["sub/"]), ("S", ["sub/b.py", "sub/c.py"])),
                "'Sub'.*no files",
            ),
            (spec(("A", ["a.py"]), ("A", ["sub/"])), "'A'.*twice"),
            (spec(("One two three four", ["a.py"])), "One two three four"),
            (spec(("A\n", ["a.py"])), "area 1"),
            (spec((None, ["a.py"])), "area 1"),
            (spec(("A", "a.py")), "'A'"),
            (spec(("A", [["a.py"]])), "'A'"),
            (spec(("A", ["a.py"], 1)), "foundation of area 'A'"),
            (spec(*many), "10 areas.*limit of 9"),
            ({**self.areas, "limits": {"areas": 1}}, "2 areas.*limit of 1"),
            ({**self.areas, "limits": {"areas": 10}}, "'areas'.*10"),
            ({**self.areas, "limits": {"lines": True}}, "'lines'.*True"),
            ({**self.areas, "limits": {"boxes": 3}}, "'boxes'"),
        ]
        for areas, message in cases:
            with self.subTest(areas=areas), self.assertRaisesRegex(ValueError, message):
                build_map(self.graph, areas=areas)

    def test_invalid_story(self):
        band = {"id": "x", "name": "X"}
        cases = [
            ("text", "atlas-story"),
            ({"titel": "x"}, "'titel'"),
            ({"subject": 3}, "subject"),
            ({"focus": "Nope"}, "'Nope'.*A, Sub"),
            ({"focus": ["A"]}, "focus"),
            ({"areas": [{"name": "Nope"}]}, "'Nope'"),
            ({"areas": {}}, "areas"),
            ({"areas": [{"name": "A"}, {"name": "A"}]}, "'A'.*twice"),
            ({"areas": [{"name": "A", "role": "x" * 51}]}, "'A'.*50"),
            ({"areas": [{"name": "A", "color": "red"}]}, "'color'"),
            ({"areas": [{"name": "A", "band": "x"}]}, "'A'.*band 'x'"),
            ({"bands": [{"id": "x", "name": "one two three four"}]}, "one two three four"),
            ({"bands": [band, band]}, "'x'"),
            ({"bands": [{"name": "X"}]}, "band 1"),
            ({"bands": [band], "areas": [{"name": "A", "band": "x"}]}, "'Sub' has no band"),
            ({"show": ["gone.py"]}, "'gone.py'"),
            ({"show": "a.py"}, "show"),
            ({"show": ["src/pkg/a.py"]}, "'src/pkg/a.py'"),
        ]
        for story, message in cases:
            with self.subTest(story=story), self.assertRaisesRegex(ValueError, message):
                build_map(self.graph, areas=self.areas, story=story)

    def test_limits_of_a_valid_story(self):
        story = {"areas": [{"name": "A", "role": "x" * 50}], "routes": "ignored"}
        self.assertEqual(
            build_map(self.graph, areas=self.areas, story=story).areas[0].role, "x" * 50
        )

    def test_limits_of_the_story_texts(self):
        def story(field, text):
            if field in ("subject", "sentence"):
                return {field: text}
            return {
                "bands": [{"id": "x", "name": "X", field: text}],
                "areas": [{"name": name, "band": "x"} for name in ("A", "Sub")],
            }

        for field, limit, label in (
            ("subject", 60, "subject of"),
            ("sentence", 200, "sentence of"),
            ("name", 60, "name of band 1 in"),
            ("note", 100, "note of band 1 in"),
        ):
            with self.subTest(field=field):
                longest = "é" * limit
                data = build_map(self.graph, areas=self.areas, story=story(field, longest))
                self.assertIn(
                    longest,
                    (
                        data.title,
                        data.sentence,
                        *(b.name for b in data.bands),
                        *(b.note for b in data.bands),
                    ),
                )
                with self.assertRaisesRegex(
                    ValueError, f"^{label} .atlas-story.json has more than {limit} char"
                ):
                    build_map(self.graph, areas=self.areas, story=story(field, longest + "é"))


class TestLoadMapFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name, "repo")
        self.root.mkdir()

    def test_missing_and_present(self):
        self.assertEqual(load_map_files(self.root), (None, None))
        (self.root / ".atlas-story.json").write_text('{"subject": "é"}', encoding="utf-8-sig")
        self.assertEqual(load_map_files(self.root), (None, {"subject": "é"}))

    def test_invalid_files_are_named(self):
        for content in (b"{", b"null", b"[]", b"\xff", b"[" * 200_000):
            for name in (".atlas-areas.json", ".atlas-story.json"):
                with self.subTest(content=content[:5], name=name):
                    path = self.root / name
                    path.write_bytes(content)
                    with self.assertRaisesRegex(ValueError, name):
                        load_map_files(self.root)
                    path.unlink()
        (self.root / ".atlas-areas.json").mkdir()
        with self.assertRaisesRegex(ValueError, "atlas-areas"):
            load_map_files(self.root)

    def link(self, link, target):
        """Link to a file or folder, with a junction where Windows allows no more."""
        try:
            link.symlink_to(target, target_is_directory=target.is_dir())
        except OSError:
            if os.name != "nt":
                raise
            import _winapi

            _winapi.CreateJunction(str(target if target.is_dir() else target.parent), str(link))

    def test_a_link_is_refused_wherever_it_leads(self):
        inside, outside = self.root / "inside.json", self.root.parent / "outside.json"
        for target in (inside, outside):
            target.write_text("{}", encoding="utf-8")
        gone = self.root / "gone"
        for name in (".atlas-areas.json", ".atlas-story.json"):
            path = self.root / name
            for kind, make, target in (
                ("inside", self.link, inside),
                ("outside", self.link, outside),
                ("folder", self.link, self.root.parent),
                ("dangling", self.link, gone),
                ("hard link", lambda link, to: link.hardlink_to(to), inside),
            ):
                with self.subTest(name=name, kind=kind):
                    if target == gone:
                        gone.mkdir()
                    make(path, target)
                    if target == gone:
                        gone.rmdir()
                    with self.assertRaisesRegex(ValueError, f"{name}: it is a link"):
                        load_map_files(self.root)
                    # A junction is removed like a folder on some versions of Windows.
                    try:
                        path.unlink()
                    except OSError:
                        path.rmdir()

    def test_a_root_reached_through_a_link_works(self):
        (self.root / ".atlas-story.json").write_text("{}", encoding="utf-8")
        linked = self.root.parent / "linked"
        self.link(linked, self.root)
        self.assertEqual(load_map_files(linked), (None, {}))

    def test_size_limit(self):
        for name in (".atlas-areas.json", ".atlas-story.json"):
            with self.subTest(name=name):
                path = self.root / name
                path.write_bytes(b"{}".ljust(262_144))
                self.assertIn({}, load_map_files(self.root))
                path.write_bytes(b"{}".ljust(262_145))
                with self.assertRaisesRegex(ValueError, f"{name}.*larger than 262144 bytes"):
                    load_map_files(self.root)
                path.unlink()

    def test_a_file_that_is_too_large_is_not_read_to_the_end(self):
        path = self.root / ".atlas-areas.json"
        path.write_bytes(b"{}")
        stream = mock.MagicMock(wraps=io.BytesIO(b" " * 1_000_000))
        stream.__enter__.return_value = stream
        with (
            mock.patch.object(Path, "open", return_value=stream),
            self.assertRaisesRegex(ValueError, "atlas-areas.*larger"),
        ):
            load_map_files(self.root)
        stream.read.assert_called_once_with(262_145)


if __name__ == "__main__":
    unittest.main()
