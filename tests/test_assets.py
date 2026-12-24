import json
import re
import sys
import unittest
from importlib.resources import files
from pathlib import Path
from xml.etree import ElementTree

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_ROOT / "src"))

from repo_atlas.assets import icon, icon_html, read_asset  # noqa: E402
from repo_atlas.design import (  # noqa: E402
    _CONTRAST,
    BUILTIN_PRESETS,
    load_profile,
    render_tokens_css,
)

_SOURCE = _ROOT / "artifacts" / "default"
_VARIABLE = re.compile(r"^ *(--[\w-]+): (.*);$", re.MULTILINE)
_COLOR = re.compile(r"#[0-9a-fA-F]{3}|rgba?\(|hsla?\(")


class TestIcons(unittest.TestCase):
    def test_shapes_have_no_color_and_name_a_token(self):
        for name in read_asset("icons.json"):
            with self.subTest(icon=name):
                shape = icon(name)
                self.assertNotRegex(shape.svg, _COLOR)
                self.assertIn("currentColor", shape.svg)
                for profile in BUILTIN_PRESETS.values():
                    self.assertIn(f"{shape.token}: ", render_tokens_css(profile))
                self.assertEqual({len(row) for row in shape.bitmap}, {14})
                self.assertEqual(len(shape.bitmap), 14)
                self.assertLessEqual(set("".join(shape.bitmap)), set("#."))

    def test_html_is_hidden_from_screen_readers_and_well_formed(self):
        element = ElementTree.fromstring(icon_html("warning", 24))
        self.assertEqual((element.get("aria-hidden"), element.get("width")), ("true", "24"))

    def test_unknown_icon(self):
        with self.assertRaises(ValueError):
            icon("nope")

    def test_package_and_design_language_agree(self):
        """The package ships copies, so a change to one has to reach the other."""
        for name, source in (("icons.json", "icons/icons.json"),
                             ("yggdrasil.json", "profile.v2.json")):
            packaged = json.loads(
                files("repo_atlas").joinpath("assets", name).read_text(encoding="utf-8"))
            self.assertEqual(packaged, json.loads((_SOURCE / source).read_text(encoding="utf-8")))

    def test_contrast_pairs_match_the_design_language(self):
        language = json.loads((_SOURCE / "language.json").read_text(encoding="utf-8"))
        self.assertEqual(
            sorted(_CONTRAST),
            sorted((pair["color"], pair["on"], pair["at_least"]) for pair in language["contrast"]))


class TestFormat2(unittest.TestCase):
    def test_missing_colors_follow_the_final_accent(self):
        for name in ("claude-editorial", "cool-editorial"):
            light = BUILTIN_PRESETS[name].light
            self.assertIsNone(light.focus_edge)
            self.assertEqual(light.filled("light").focus_edge, light.accent)
            self.assertEqual(light.filled("light").warning, "#795522")

    def test_packaged_presets_set_everything(self):
        for name in ("yggdrasil", "parchment"):
            with self.subTest(preset=name):
                profile = load_profile(name)
                self.assertEqual(profile.name, name)
                self.assertEqual(profile.light.filled("light"), profile.light)
                self.assertEqual(profile.dark.filled("dark"), profile.dark)

    def test_parchment_matches_its_design(self):
        def blocks(css):
            """The variables of each rule: light, dark media query, dark and light attribute."""
            return [dict(_VARIABLE.findall(part)) for part in css.split(" color-scheme: ")[1:]]

        profile = load_profile("parchment")
        expected = blocks((_SOURCE / "profiles" / "parchment.css").read_text(encoding="utf-8"))
        actual = blocks(render_tokens_css(profile))
        self.assertEqual((len(expected), len(actual)), (4, 4))
        for want, got in zip(expected, actual):
            self.assertTrue(want)
            self.assertEqual({name: got.get(name) for name in want}, want)

        claude = BUILTIN_PRESETS["claude-editorial"]
        self.assertEqual(profile.brand, claude.brand)
        self.assertEqual(profile.layout, claude.layout)


if __name__ == "__main__":
    unittest.main()
