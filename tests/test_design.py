import json
import os
import pickle
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from atlas.output.design import (
    BUILTIN_PRESETS,
    create_profile_template,
    load_profile,
    load_profile_bytes,
    render_style_guide_md,
    render_tokens_css,
    weak_contrast,
)
from tests.helpers import TempDirCase


class _TempDirTest(TempDirCase):
    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        return path


class PresetTests(unittest.TestCase):
    def test_default_is_yggdrasil(self):
        self.assertIs(load_profile(None), BUILTIN_PRESETS["yggdrasil"])

    def test_claude_editorial(self):
        profile = load_profile("claude-editorial")
        self.assertEqual(
            (
                profile.light.paper,
                profile.light.paper_alt,
                profile.light.surface,
                profile.light.ink,
                profile.light.accent,
                profile.light.danger,
            ),
            ("#f5f4ed", "#f0eee6", "#faf9f5", "#141413", "#c96442", "#b83a2d"),
        )
        self.assertEqual(
            (
                profile.dark.paper,
                profile.dark.paper_alt,
                profile.dark.surface,
                profile.dark.ink,
                profile.dark.accent,
                profile.dark.danger,
            ),
            ("#141413", "#1f1f1d", "#1a1a18", "#f5f4ed", "#d97757", "#e06c60"),
        )
        layout = profile.layout
        self.assertEqual(
            (
                layout.grid_unit,
                layout.radius,
                layout.stroke_width,
                layout.max_accents,
                layout.allow_shadows,
            ),
            (4, 4, 1.25, 2, False),
        )

    def test_cool_editorial(self):
        profile = load_profile("cool-editorial")
        self.assertEqual(
            (profile.light.paper, profile.light.paper_alt, profile.light.ink, profile.light.accent),
            ("#f5f5f5", "#ececec", "#2d3142", "#bf4520"),
        )
        self.assertEqual(
            (profile.dark.paper, profile.dark.paper_alt, profile.dark.ink, profile.dark.accent),
            ("#2d3142", "#393e53", "#f5f5f5", "#f08a59"),
        )


class LoadTests(_TempDirTest):
    def test_partial_multi_level_extends_with_relative_and_absolute_paths(self):
        base = self.write(
            "shared/base.json",
            {"extends": "cool-editorial", "light": {"accent": "#123456"}, "layout": {"radius": 8}},
        )
        self.write("shared/middle.json", {"extends": str(base), "brand": {"footer": "Acme"}})
        leaf = self.write(
            "leaf.json",
            {
                "schema_version": 1,
                "name": "leaf",
                "extends": "shared/middle.json",
                "layout": {"max_accents": 3},
            },
        )
        profile = load_profile(leaf)
        self.assertEqual(profile, load_profile(str(leaf)))
        self.assertEqual(profile.name, "leaf")
        self.assertEqual(profile.extends, "shared/middle.json")
        self.assertEqual(profile.light.accent, "#123456")
        self.assertEqual(profile.light.paper, "#f5f5f5")
        self.assertEqual(profile.brand.footer, "Acme")
        self.assertEqual((profile.layout.radius, profile.layout.max_accents), (8, 3))

    def test_auto_discovery_and_explicit_spec_precedence(self):
        self.assertEqual(load_profile(repo_root=self.root).name, "yggdrasil")
        self.write(".atlas-design.json", {"name": "repo", "dark": {"ink": "#fff"}})
        found = load_profile(repo_root=self.root)
        self.assertEqual(
            (found.name, found.dark.ink, found.light.paper), ("repo", "#fff", "#f2f0e8")
        )
        self.assertEqual(load_profile("cool-editorial", repo_root=self.root).name, "cool-editorial")

    def test_accepts_supported_color_forms(self):
        for color in (
            "#abc",
            "#aabbcc",
            "#aabbccdd",
            "rgb(1, 2, 3)",
            "rgba(1,2,3,.5)",
            "rgb(10% 20% 30% / 40%)",
            "rgb(100%, 0%, 0%)",
            "rgba(1, 2, 3, 50%)",
        ):
            with self.subTest(color):
                path = self.write("p.json", {"light": {"accent": color}})
                self.assertEqual(load_profile(path).light.accent, color)

    def test_accepts_valid_font_lists(self):
        for font in (
            "serif",
            "Segoe UI, sans-serif",
            '"A, B" , serif',
            "'3270 Nerd',mono",
            "-apple-system, system-ui",
            '"Bob\'s Font", serif',
            '"inherit", serif',
        ):
            with self.subTest(font):
                path = self.write("p.json", {"typography": {"body": font}})
                self.assertEqual(load_profile(path).typography.body, font)

    def test_rejects_network_paths_without_touching_them(self):
        touched = []

        def spy(real):
            def wrapper(path, *args, **kwargs):
                touched.append(str(path))
                return real(path, *args, **kwargs)

            return wrapper

        def assert_rejected(*args, **kwargs):
            touched.clear()
            with (
                mock.patch("os.readlink", spy(os.readlink)),
                mock.patch("os.path.lexists", spy(os.path.lexists)),
                mock.patch.object(Path, "is_file", spy(Path.is_file)),
                mock.patch.object(Path, "read_text", spy(Path.read_text)),
                mock.patch.object(Path, "read_bytes", spy(Path.read_bytes)),
                self.assertRaisesRegex(ValueError, "network"),
            ):
                load_profile(*args, **kwargs)
            self.assertFalse([path for path in touched if "evil.invalid" in path])

        for spec in (
            r"\\evil.invalid\share\p.json",
            "//evil.invalid/share/p.json",
            r"/\evil.invalid/share/p.json",
            r"\\?\UNC\evil.invalid\share\p.json",
            r"\\.\UNC\evil.invalid\share\p.json",
        ):
            with self.subTest(spec):
                self.write(".atlas-design.json", {"extends": spec})
                assert_rejected(repo_root=self.root)
                assert_rejected(spec)
        assert_rejected(repo_root=Path("//evil.invalid/share"))

    def test_rejects_links_to_network_paths(self):
        # Links are simulated: creating them needs privileges on Windows.
        real = os.readlink

        def readlink(path):
            if Path(path).name in ("linked", "linked.json"):
                return r"\\?\UNC\evil.invalid\share"
            return real(path)

        for extends in ("linked.json", "linked/p.json", "x/../linked/../p.json"):
            with self.subTest(extends):
                self.write(".atlas-design.json", {"extends": extends})
                with (
                    mock.patch("os.readlink", readlink),
                    self.assertRaisesRegex(ValueError, "network"),
                ):
                    load_profile(repo_root=self.root)

    def test_follows_local_links(self):
        self.write("real/base.json", {"extends": "sibling.json"})
        self.write("real/sibling.json", {"light": {"ink": "#123"}})
        try:
            (self.root / "link").symlink_to(self.root / "real", target_is_directory=True)
        except OSError:
            if os.name != "nt":
                raise
            import _winapi

            _winapi.CreateJunction(str(self.root / "real"), str(self.root / "link"))
        self.write(".atlas-design.json", {"extends": "link/base.json"})
        self.assertEqual(load_profile(repo_root=self.root).light.ink, "#123")

    def test_rejects_invalid_values(self):
        cases = (
            [
                {"light": {"accent": color}}
                for color in (
                    "red",
                    "#abcd",
                    "#12",
                    "#fff; }",
                    "#fff\n",
                    "rgb(256,0,0)",
                    "rgba(0,0,0,2)",
                    "rgb(0,0,0); x",
                    "url(x)",
                    7,
                    "rgb(100%, 0, 0)",
                    "rgba(0, 0%, 0, 0.5)",
                )
            ]
            + [
                {"typography": {"body": font}}
                for font in (
                    "",
                    "a; }",
                    "a{",
                    "<b>",
                    'a"',
                    "url(x)",
                    "a\\",
                    "a /* b",
                    "a\nb",
                    "Georgia, serif,",
                    "Georgia,, serif",
                    ", serif",
                    ",",
                    " ",
                    '"A" "B"',
                    '"A" serif',
                    'Foo "A"',
                    '""',
                    '" ", serif',
                    "3270 Nerd",
                    "Foo, 1x",
                    "a.b",
                    "a/b",
                    "inherit",
                    "Georgia, INITIAL",
                )
            ]
            + [
                {"brand": {"label": "</style>"}},
                {"name": "x{y}"},
                {"name": ""},
                {"description": "a;b"},
                {"layout": {"grid_unit": 0}},
                {"layout": {"grid_unit": 1.5}},
                {"layout": {"grid_unit": True}},
                {"layout": {"radius": -1}},
                {"layout": {"radius": "4px; }"}},
                {"layout": {"stroke_width": 0}},
                {"layout": {"max_accents": 0}},
                {"layout": {"allow_shadows": "no"}},
                {"schema_version": 3},
                {"schema_version": True},
                {"light": {"acent": "#fff"}},
                {"colour": {}},
                {"light": []},
                {"extends": 3},
                {"extends": "no-such-preset"},
                {"extends": "bad\0path"},
                [],
                "{not json",
                '{"layout": {"radius": NaN}}',
                "[" * 100_000,
            ]
        )
        for case in cases:
            with self.subTest(str(case)[:80]):
                path = self.write("p.json", case)
                with self.assertRaises(ValueError):
                    load_profile(path)

    def test_rejects_unknown_specs_and_bad_discovered_file(self):
        for spec in ("nope", "", self.root / "missing.json"):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                load_profile(spec)
        (self.root / ".atlas-design.json").mkdir()
        with self.assertRaises(ValueError):
            load_profile(repo_root=self.root)

    def test_rejects_circular_extends(self):
        own = self.write("self.json", {"extends": "self.json"})
        first = self.write("a.json", {"extends": "b.json"})
        self.write("b.json", {"extends": "./a.json"})
        for path in (own, first):
            with self.subTest(path.name), self.assertRaisesRegex(ValueError, "circular"):
                load_profile(path)

    def test_format_2(self):
        path = self.write(
            "p.json",
            {
                "schema_version": 2,
                "light": {"accent": "#123456", "warning": "#654321"},
                "layout": {"line_widths": [1, 2, 4]},
            },
        )
        profile = load_profile(path)
        self.assertEqual(profile.light.filled("light").focus_edge, "#123456")
        css = render_tokens_css(profile)
        for text in ("--focus-edge: #123456;", "--warning: #654321;", "--line-3: 4px;"):
            self.assertIn(text, css)
        # A format 1 child of it still loads, and so does what it exports.
        child = load_profile(self.write("c.json", {"schema_version": 1, "extends": "p.json"}))
        again = load_profile(self.write("again.json", {**child.to_dict(), "extends": None}))
        self.assertEqual(again.light, child.light)

    def test_unset_colors_read_as_none(self):
        light = load_profile("claude-editorial").light
        self.assertIsNone(light.warning)
        self.assertNotIn("warning", vars(light))
        for copy in (replace(light), pickle.loads(pickle.dumps(light))):
            self.assertEqual((copy, hash(copy)), (light, hash(light)))
        self.assertNotEqual(replace(light, warning="#123456"), light)

    def test_format_1_rejects_newer_keys(self):
        for data in ({"light": {"warning": "#123456"}}, {"layout": {"line_widths": [1, 2, 3]}}):
            with self.assertRaisesRegex(ValueError, "needs schema_version 2"):
                load_profile(self.write("old.json", {"schema_version": 1, **data}))

    def test_line_widths_are_validated(self):
        for widths in ([1, 2], [3, 2, 1], [0, 1, 2], "123", [1, True, 3], [1, 1, 2]):
            with self.subTest(widths=widths), self.assertRaises(ValueError):
                load_profile(self.write("w.json", {"layout": {"line_widths": widths}}))

    def test_direct_construction_is_validated(self):
        with self.assertRaises(ValueError):
            replace(load_profile().light, accent="red;}")


class PartialProfileTests(_TempDirTest):
    def load(self, data, name="p.json"):
        return load_profile(self.write(name, data))

    def assert_changes(self, profile, parent, **themes):
        """``profile`` has the colors of ``parent``, apart from the given ones."""
        for theme in ("light", "dark"):
            expected = replace(getattr(parent.filled(), theme), **themes.get(theme, {}))
            self.assertEqual(getattr(profile, theme), expected)

    def test_left_out_values_come_from_yggdrasil(self):
        default = BUILTIN_PRESETS["yggdrasil"]
        self.assertEqual(self.load({}), default)
        self.assertEqual(self.load({"light": {}, "layout": {}}), default)
        self.assertEqual(
            self.load({"typography": {"body": "serif"}}),
            replace(default, typography=replace(default.typography, body="serif")),
        )
        self.assertEqual(
            self.load({"dark": {"ink": "#fff"}}),
            # The main path follows the ink.
            replace(default, dark=replace(default.dark, ink="#fff", path_1="#fff")),
        )

    def test_accent_decides_its_linked_colors_in_the_same_theme(self):
        default = BUILTIN_PRESETS["yggdrasil"]
        for theme, tint in (
            ("light", "rgba(18, 52, 86, 0.10)"),
            ("dark", "rgba(18, 52, 86, 0.16)"),
        ):
            linked = {
                "accent": "#123456",
                "accent_tint": tint,
                "focus": tint,
                "focus_edge": "#123456",
            }
            with self.subTest(theme):
                self.assert_changes(
                    self.load({theme: {"accent": "#123456"}}), default, **{theme: linked}
                )
                own = {"accent": "#123456", "focus": "#abcdef"}
                self.assert_changes(self.load({theme: own}), default, **{theme: {**linked, **own}})

    def test_other_linked_colors(self):
        default = BUILTIN_PRESETS["yggdrasil"]
        self.assert_changes(
            self.load({"light": {"accent_tint": "#eee"}}),
            default,
            light={"accent_tint": "#eee", "focus": "#eee"},
        )
        self.assert_changes(
            self.load({"dark": {"change": "#9cf"}}),
            default,
            dark={"change": "#9cf", "on_focus_change": "#9cf"},
        )
        self.assert_changes(
            self.load({"light": {"change": "#036", "on_focus_change": "#025"}}),
            default,
            light={"change": "#036", "on_focus_change": "#025"},
        )

    def test_tint_of_every_color_form(self):
        for color, channels in (
            ("#abc", "170, 187, 204"),
            ("#01020380", "1, 2, 3"),
            ("rgb(100%, 0%, 20%)", "255, 0, 51"),
            ("rgba(1 2 3 / 50%)", "1, 2, 3"),
        ):
            with self.subTest(color):
                self.assertEqual(
                    self.load({"light": {"accent": color}}).light.accent_tint,
                    f"rgba({channels}, 0.10)",
                )

    def test_links_apply_to_each_file_of_a_chain(self):
        self.write("base.json", {"light": {"accent": "#123456", "focus": "#eeeeee"}})
        kept = self.load({"extends": "base.json", "light": {"ink": "#000"}})
        self.assertEqual((kept.light.focus, kept.light.focus_edge), ("#eeeeee", "#123456"))
        decided = self.load({"extends": "base.json", "light": {"accent": "#654321"}})
        self.assertEqual(
            (decided.light.focus, decided.light.focus_edge), ("rgba(101, 67, 33, 0.10)", "#654321")
        )

    def test_left_out_values_come_from_the_named_parent(self):
        for name, parent in BUILTIN_PRESETS.items():
            with self.subTest(name):
                profile = self.load({"extends": name, "light": {"muted": "#333"}})
                # Also the colors that the preset itself leaves to filled().
                self.assert_changes(profile, parent, light={"muted": "#333"})
                self.assertEqual(
                    (profile.typography, profile.layout, profile.brand),
                    (parent.typography, parent.layout, parent.brand),
                )


class BytesTests(_TempDirTest):
    PARENT = {
        "name": "org",
        "extends": "parchment",
        "light": {"accent": "#123456", "paper": "#ffffff", "path_2": None},
        "layout": {"radius": 7, "line_widths": [1, 2, 3]},
    }
    CHILD = {
        "name": "team",
        "extends": "org.json",
        "brand": {"label": "Team"},
        "light": {"ink": "#101010", "change": "#005500"},
        "dark": {"accent": "#ffcc00"},
    }

    def test_matches_loading_the_same_file(self):
        for data in ({}, {"name": "x"}, {"extends": "claude-editorial"}, self.PARENT):
            path = self.write("one.json", data)
            with self.subTest(data):
                self.assertEqual(load_profile_bytes(path.read_bytes()), load_profile(path))

    def test_parent_matches_a_chain_of_files(self):
        self.write("org.json", self.PARENT)
        path = self.write("team.json", self.CHILD)
        parent = load_profile_bytes(json.dumps(self.PARENT).encode())
        profile = load_profile_bytes(path.read_bytes(), parent=parent)
        self.assertEqual(profile, load_profile(path))
        self.assertEqual((profile.layout.radius, profile.brand.label), (7, "Team"))

    def test_parent_comes_before_the_preset_in_extends(self):
        parent = BUILTIN_PRESETS["claude-editorial"]
        profile = load_profile_bytes(b'{"extends": "cool-editorial"}', parent=parent)
        self.assertEqual(profile.light, parent.filled().light)
        self.assertEqual(profile.extends, "cool-editorial")
        self.assertIs(load_profile("claude-editorial"), parent)

    def test_byte_order_mark_is_accepted(self):
        self.assertEqual(load_profile_bytes(b'\xef\xbb\xbf{"name": "x"}').name, "x")

    def test_never_reads_the_file_in_extends(self):
        path = self.write("org.json", self.PARENT)
        for extends in (str(path), "org/brand@1.0.0", "//server/share/x.json"):
            with (
                self.subTest(extends),
                self.assertRaisesRegex(ValueError, "not a built-in preset"),
            ):
                load_profile_bytes(json.dumps({"extends": extends}).encode())

    def test_rejects_what_a_file_may_not_hold(self):
        for content in (
            b"",
            b"{",
            b"\xff",
            b"[]",
            b"[" * 200_000,
            b'{"nmae": "x"}',
            b'{"light": []}',
            b'{"light": {"papr": "#fff"}}',
            b'{"light": {"paper": "red;}"}}',
            b'{"typography": {"body": "url(x)"}}',
            b'{"layout": {"grid_unit": 0}}',
            b'{"schema_version": 3}',
            b'{"schema_version": 1, "light": {"change": "#000000"}}',
            b'{"extends": ""}',
            b'{"extends": 1}',
        ):
            for parent in (None, BUILTIN_PRESETS["parchment"]):
                with self.subTest(content[:60], parent=parent), self.assertRaises(ValueError):
                    load_profile_bytes(content, parent=parent)


class ContrastTests(_TempDirTest):
    def test_presets(self):
        for name in ("yggdrasil", "parchment"):
            self.assertEqual(weak_contrast(BUILTIN_PRESETS[name]), [])
        self.assertIn(
            "light theme: accent (#c96442) on paper (#f5f4ed) has a contrast of 3.53:1, "
            "below 4.5:1",
            weak_contrast(BUILTIN_PRESETS["claude-editorial"]),
        )

    def test_translucent_colors_are_blended(self):
        default = BUILTIN_PRESETS["yggdrasil"]
        # Clear fills show the paper, on which the text is readable.
        clear = replace(default, dark=replace(default.dark, focus="rgba(255, 255, 255, 0)"))
        self.assertEqual(weak_contrast(clear), [])
        faint = replace(default, dark=replace(default.dark, danger="rgba(255, 255, 255, 0.1)"))
        self.assertEqual(
            [message.split(" (")[0] for message in weak_contrast(faint)], ["dark theme: danger"] * 2
        )

    def test_lowest_value_depends_on_the_pair(self):
        # #808080 on white has 3.94:1, enough for a line but not for text.
        light = replace(
            BUILTIN_PRESETS["yggdrasil"].light, paper="#fff", structure="#808080", accent="#808080"
        )
        weak = weak_contrast(replace(BUILTIN_PRESETS["yggdrasil"], light=light))
        self.assertEqual(len(weak), 1)
        self.assertIn("accent (#808080) on paper (#fff) has a contrast of 3.94:1", weak[0])


class CompilerTests(_TempDirTest):
    def test_tokens_css(self):
        profile = load_profile("claude-editorial")
        css = render_tokens_css(profile)
        root, rest = css.split("@media (prefers-color-scheme: dark)")
        for name in (
            "paper",
            "paper-alt",
            "surface",
            "ink",
            "ink-strong",
            "muted",
            "soft",
            "rule",
            "rule-solid",
            "accent",
            "accent-tint",
            "danger",
            "danger-tint",
            "font-display",
            "font-body",
            "font-mono",
        ):
            self.assertIn(f"--{name}: ", root)
        self.assertIn("--radius: 4px;", root)
        self.assertIn("--stroke-width: 1.25px;", root)
        self.assertIn("--paper: #f5f4ed;", root)
        self.assertIn("--paper: #141413;", rest)
        dark = rest.split('[data-theme="dark"] {')[1].split("}")[0]
        light = rest.split('[data-theme="light"] {')[1].split("}")[0]
        self.assertIn("--accent: #d97757;", dark)
        self.assertIn("--accent: #c96442;", light)
        self.assertEqual(css.count("{"), css.count("}"))

    def test_style_guide(self):
        guide = render_style_guide_md(load_profile("claude-editorial"))
        for text in (
            "Design Contract: claude-editorial",
            "| `--accent` | `#c96442` | `#d97757` |",
            "4px grid",
            "at most 2 focal",
            "No shadows and no gradients",
            "offline",
            "inline SVG",
            "Claude, Codex, Gemini",
        ):
            self.assertIn(text, guide)

    def test_template_round_trips(self):
        template = create_profile_template("acme", extends="cool-editorial")
        profile = load_profile(self.write("acme.json", template))
        self.assertEqual(
            (profile.name, profile.extends, profile.light.paper),
            ("acme", "cool-editorial", "#f5f5f5"),
        )
        self.assertEqual(create_profile_template("x")["extends"], "yggdrasil")
        with self.assertRaises(ValueError):
            create_profile_template("a<b")

    def test_to_dict_round_trips(self):
        profile = load_profile()
        data = profile.to_dict()
        self.assertEqual(load_profile(self.write("full.json", data)), profile)
        data["light"]["paper"] = "#000"
        self.assertEqual(profile.light.paper, "#f2f0e8")


if __name__ == "__main__":
    unittest.main()
