import ast
import copy
import json
import re
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest import mock

from repo_atlas.analysis.models import Module, RepoGraph
from repo_atlas.analysis.system_map import build_map, load_map_files
from repo_atlas.project import brief as brief_module
from repo_atlas.project import session as session_module
from repo_atlas.project.brief import (
    AUDIENCES,
    BRIEF_FILENAME,
    SCOPES,
    TARGETS,
    AtlasBrief,
    load_brief,
)
from repo_atlas.project.session import (
    AtlasSession,
    SessionOverrides,
    SessionRevision,
    create_session,
    export_repo_config,
    load_session,
    refine_session,
    save_session,
)
from tests.helpers import TempDirCase

STORY = ".atlas-story.json"
DEFAULTS = {"audience": "architect", "target": "web", "scope": "package", "design": None}


class TestAtlasBrief(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(AtlasBrief().to_dict(), DEFAULTS)
        self.assertEqual(AtlasBrief.from_dict({}), AtlasBrief())
        with self.assertRaises(FrozenInstanceError):
            AtlasBrief().audience = "executive"

    def test_every_valid_choice_round_trips(self):
        for key, values in (
            ("audience", AUDIENCES),
            ("target", TARGETS),
            ("scope", (*SCOPES, "area:Safety guards", "area:a:b")),
            ("design", (None, "yggdrasil", "styles/mine.json")),
        ):
            for value in values:
                with self.subTest(key=key, value=value):
                    data = AtlasBrief.from_dict({key: value}).to_dict()
                    self.assertEqual(data, {**DEFAULTS, key: value})
                    self.assertEqual(AtlasBrief.from_dict(data).to_dict(), data)

    def test_invalid_values(self):
        for key, values in (
            ("audience", ("", "Architect", None, 1, ["architect"])),
            ("target", ("pdf", None, {})),
            ("scope", ("", "area", "area:", "area:  ", "area:a\nb", "Area:x", None, 3)),
            ("design", ("", "  ", 5, [], "a\0b")),
        ):
            for value in values:
                with self.subTest(key=key, value=value):
                    with self.assertRaisesRegex(ValueError, key):
                        AtlasBrief.from_dict({key: value})
                    with self.assertRaisesRegex(ValueError, key):
                        AtlasBrief(**{key: value})

    def test_unknown_keys_and_other_types(self):
        with self.assertRaisesRegex(ValueError, "'colour'"):
            AtlasBrief.from_dict({"colour": "red"})
        for data in (None, [], "web"):
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, "JSON object"):
                AtlasBrief.from_dict(data)

    def test_json_schema(self):
        schema = AtlasBrief.json_schema()
        self.assertEqual(json.loads(json.dumps(schema)), schema)
        self.assertEqual(schema["type"], "object")
        self.assertIs(schema["additionalProperties"], False)
        properties = schema["properties"]
        self.assertEqual({key: value["default"] for key, value in properties.items()}, DEFAULTS)
        self.assertEqual(properties["audience"]["enum"], list(AUDIENCES))
        self.assertEqual(properties["target"]["enum"], list(TARGETS))
        self.assertEqual(properties["design"]["type"], ["string", "null"])
        choices, area = properties["scope"]["anyOf"]
        self.assertEqual(choices["enum"], list(SCOPES))
        self.assertTrue(re.search(area["pattern"], "area:Safety guards"))
        for scope in ("area:", "area: ", "my area:x"):
            self.assertIsNone(re.search(area["pattern"], scope))
        properties.clear()
        self.assertTrue(AtlasBrief.json_schema()["properties"])


class TestLoadBrief(TempDirCase):
    def test_order_of_sources(self):
        self.assertEqual(load_brief(), AtlasBrief())
        self.assertEqual(load_brief(repo_root=self.root), AtlasBrief())
        (self.root / BRIEF_FILENAME).write_text('{"target": "slides"}', encoding="utf-8")
        self.assertEqual(load_brief(repo_root=self.root), AtlasBrief(target="slides"))
        explicit = self.root / "other.json"
        explicit.write_text('{"target": "agent"}', encoding="utf-8-sig")
        for path in (explicit, str(explicit)):
            self.assertEqual(load_brief(path, repo_root=self.root), AtlasBrief(target="agent"))

    def test_invalid_files_are_named(self):
        path = self.root / BRIEF_FILENAME
        for content in (b"{", b"[]", b"null", b"\xff", b'{"target": "pdf"}', b'{"x": 1}'):
            path.write_bytes(content)
            for args in ({"path": path}, {"repo_root": self.root}):
                with (
                    self.subTest(content=content, args=args),
                    self.assertRaisesRegex(ValueError, re.escape(BRIEF_FILENAME)),
                ):
                    load_brief(**args)

    def test_a_missing_explicit_file_is_an_error(self):
        for path in (self.root / "gone.json", self.root, ""):
            with self.subTest(path=path), self.assertRaises(ValueError):
                load_brief(path, repo_root=self.root)

    def test_a_linked_repository_file_is_refused(self):
        other = self.root / "other.json"
        other.write_text("{}", encoding="utf-8")
        (self.root / BRIEF_FILENAME).hardlink_to(other)
        with self.assertRaisesRegex(ValueError, "it is a link"):
            load_brief(repo_root=self.root)

    def test_network_paths_are_refused(self):
        for args in ({"path": "//server/share/brief.json"}, {"repo_root": Path("//server/share")}):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, "network"):
                load_brief(**args)


class TestSession(TempDirCase):
    def session(self):
        return create_session(self.root, session_id="s1")

    def test_create(self):
        session = self.session()
        self.assertEqual(session, AtlasSession("s1", str(self.root), AtlasBrief()))
        self.assertEqual(
            create_session(self.root, brief=AtlasBrief(target="agent")).brief.target, "agent"
        )
        self.assertNotEqual(
            create_session(self.root).session_id, create_session(self.root).session_id
        )
        self.assertEqual(list(self.root.iterdir()), [])

    def test_refine_appends_and_does_not_mutate(self):
        first = self.session()
        before = first.to_dict()
        brief_patch = {"audience": "executive"}
        overrides_patch = {
            "rename_areas": {"b": "Two", "a": "One"},
            "title": "Atlas",
            "main_route_steps": [{"name": "Start"}],
        }
        hashes = {"report.html": "abc"}
        given = copy.deepcopy((brief_patch, overrides_patch, hashes))
        second = refine_session(
            first,
            feedback="Shorter",
            brief_patch=brief_patch,
            overrides_patch=overrides_patch,
            artifact_hashes=hashes,
        )
        second_before = second.to_dict()
        third = refine_session(second, feedback="No title", overrides_patch={"title": None})

        self.assertEqual((brief_patch, overrides_patch, hashes), given)
        self.assertEqual(first.to_dict(), before)
        self.assertEqual(second.to_dict(), second_before)
        self.assertEqual(second.brief, AtlasBrief(audience="executive"))
        self.assertEqual(second.overrides.rename_areas, (("a", "One"), ("b", "Two")))
        self.assertEqual(second.overrides.title, "Atlas")
        self.assertIsNone(third.overrides.title)
        self.assertEqual(third.overrides.main_route_steps, ({"name": "Start"},))
        self.assertEqual(third.brief, second.brief)
        self.assertEqual([r.rev_id for r in third.revisions], ["rev-1", "rev-2"])
        self.assertEqual(third.revisions[0], second.revisions[0])
        self.assertEqual(third.revisions[0].feedback, "Shorter")
        self.assertEqual(third.revisions[0].artifact_hashes, hashes)
        self.assertEqual(
            third.revisions[0].patch, {"brief": brief_patch, "overrides": overrides_patch}
        )

        # Nothing is shared with what the caller holds.
        overrides_patch["main_route_steps"][0]["name"] = "Changed"
        hashes.clear()
        third.to_dict()["revisions"][0]["patch"].clear()
        self.assertEqual(second.to_dict(), second_before)

    def test_invalid_patches(self):
        for args in (
            {"brief_patch": {"target": "pdf"}},
            {"brief_patch": {"x": 1}},
            {"brief_patch": []},
            {"overrides_patch": []},
            {"overrides_patch": {"x": 1}},
            {"overrides_patch": {"exclude_paths": "docs"}},
            {"overrides_patch": {"exclude_paths": [""]}},
            {"overrides_patch": {"exclude_paths": None}},
            {"overrides_patch": {"rename_areas": {"a": ""}}},
            {"overrides_patch": {"rename_areas": [["a", "b"], ["a", "c"]]}},
            {"overrides_patch": {"rename_areas": ["ab"]}},
            {"overrides_patch": {"focus_area": 1}},
            {"overrides_patch": {"title": "x" * 61}},
            {"overrides_patch": {"sentence": "x" * 201}},
            {"overrides_patch": {"main_route_steps": [{}]}},
            {"overrides_patch": {"main_route_steps": [{"name": 1}]}},
            {"artifact_hashes": {"a": 1}},
            {"artifact_hashes": []},
            {"feedback": None},
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                refine_session(self.session(), **{"feedback": "x", **args})

    def test_save_and_load(self):
        session = self.session()
        for number in range(3):
            session = refine_session(
                session,
                feedback=f"é {number}\n",
                brief_patch={"scope": "area:Core"},
                overrides_patch={
                    "exclude_paths": ("docs", "tests"),
                    "focus_area": "Core",
                    "rename_areas": (("core", "Core"),),
                    "sentence": "Ünï.",
                    "main_route_steps": ({"name": "Start", "role": "Go"},),
                },
                artifact_hashes={"report.md": str(number)},
            )
        path = self.root / "new" / "session.json"
        self.assertEqual(save_session(session, path), path)
        self.assertEqual(load_session(path), session)
        self.assertEqual(AtlasSession.from_dict(session.to_dict()), session)
        save_session(self.session(), path)
        self.assertEqual(load_session(path), self.session())
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_a_failed_save_keeps_the_old_file(self):
        path = save_session(self.session(), self.root / "session.json")
        with mock.patch("os.replace", side_effect=OSError), self.assertRaises(OSError):
            save_session(refine_session(self.session(), feedback="x"), path)
        self.assertEqual(load_session(path), self.session())
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_invalid_session_files(self):
        valid = refine_session(self.session(), feedback="x").to_dict()
        revision = valid["revisions"][0]
        path = self.root / "session.json"
        for data in (
            [],
            {},
            {**valid, "x": 1},
            {**valid, "session_id": ""},
            {**valid, "repo_root": None},
            {**valid, "brief": None},
            {**valid, "overrides": None},
            {**valid, "revisions": {}},
            {**valid, "revisions": [revision, revision]},
            {**valid, "revisions": [{**revision, "rev_id": "rev-2"}]},
            {**valid, "revisions": [{**revision, "created_at_utc": "today"}]},
            {**valid, "revisions": [{**revision, "created_at_utc": "2026-12-23T10:00:00"}]},
            {**valid, "revisions": [{**revision, "patch": []}]},
            {**valid, "revisions": [{"rev_id": "rev-1"}]},
        ):
            with self.subTest(data=data):
                path.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "session.json"):
                    load_session(path)
        path.unlink()
        with self.assertRaisesRegex(ValueError, "session.json"):
            load_session(path)

    def test_a_patch_must_be_json(self):
        for value in (float("nan"), {1, 2}, Path("x")):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "patch"):
                SessionRevision("rev-1", "2026-12-23T10:00:00Z", "", {"brief": value}, {})


class TestExport(TempDirCase):
    def session(self, **overrides):
        return AtlasSession(
            "s1",
            "repo",
            AtlasBrief(target="design-doc", scope="area:Core"),
            SessionOverrides(**overrides),
        )

    def test_only_the_brief_without_a_story(self):
        target = self.root / "new"
        session = self.session(exclude_paths=("docs",), focus_area="Core")
        self.assertEqual(export_repo_config(session, target), [target / BRIEF_FILENAME])
        self.assertEqual(list(target.iterdir()), [target / BRIEF_FILENAME])
        self.assertEqual(load_brief(repo_root=target), session.brief)

    def test_each_story_override_writes_a_story_that_the_map_accepts(self):
        steps = ({"name": "Start"}, {"name": "Stop", "can_end_as": "Refused"})
        graph = RepoGraph(repo_root="demo", modules=[Module("m", "m.py", "", "module")])
        for overrides, expected in (
            ({"title": "Atlas"}, {"subject": "Atlas"}),
            ({"sentence": "It maps."}, {"sentence": "It maps."}),
            (
                {"main_route_steps": steps},
                {"routes": [{"title": "Main route", "steps": list(steps)}]},
            ),
        ):
            with self.subTest(overrides=overrides), tempfile.TemporaryDirectory() as folder:
                target = Path(folder)
                self.assertEqual(
                    export_repo_config(self.session(**overrides), target),
                    [target / BRIEF_FILENAME, target / STORY],
                )
                story = load_map_files(target)[1]
                self.assertEqual(story, expected)
                data = build_map(graph, story=story)
                self.assertEqual(data.title, overrides.get("title", "demo"))
                self.assertEqual(data.sentence, overrides.get("sentence", ""))

    def test_an_existing_story_keeps_its_other_content(self):
        other = {"title": "Release", "steps": []}
        path = self.root / STORY
        path.write_text(
            json.dumps(
                {
                    "subject": "Old",
                    "focus": "Core",
                    "routes": [other, {"title": "Main route", "steps": [{"name": "Old"}]}],
                }
            ),
            encoding="utf-8",
        )
        session = self.session(title="New", main_route_steps=({"name": "Start"},))
        expected = {
            "subject": "New",
            "focus": "Core",
            "routes": [{"title": "Main route", "steps": [{"name": "Start"}]}, other],
        }
        for _ in range(2):
            export_repo_config(session, self.root)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), expected)

    def test_new_steps_replace_those_of_main_route(self):
        path = self.root / STORY
        path.write_text(json.dumps({"main_route": [{"label": "Old"}]}), encoding="utf-8")
        export_repo_config(self.session(main_route_steps=({"name": "Start"},)), self.root)
        self.assertEqual(
            json.loads(path.read_text(encoding="utf-8")),
            {"routes": [{"title": "Main route", "steps": [{"name": "Start"}]}]},
        )

    def test_nothing_is_written_over_an_invalid_story(self):
        path = self.root / STORY
        for content in ("{", '{"routes": 1}'):
            with self.subTest(content=content):
                path.write_text(content, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "atlas-story"):
                    export_repo_config(
                        self.session(main_route_steps=({"name": "Start"},)), self.root
                    )
                self.assertEqual(path.read_text(encoding="utf-8"), content)
                self.assertEqual(list(self.root.iterdir()), [path])


class TestPurity(unittest.TestCase):
    def test_no_console_or_exit(self):
        for module in (brief_module, session_module):
            tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
            names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
            self.assertFalse(names & {"print", "input", "exit", "quit", "sys"}, module.__name__)


if __name__ == "__main__":
    unittest.main()
