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

    def test_packaged_assets_load_as_valid_json(self):
        for name in ("icons.json", "yggdrasil.json"):
            data = json.loads(
                files("repo_atlas").joinpath("assets", name).read_text(encoding="utf-8")
            )
            self.assertIsInstance(data, dict)
            self.assertTrue(data)

    def test_contrast_pairs_are_defined(self):
        self.assertTrue(_CONTRAST)
        for color, on, minimum in _CONTRAST:
            self.assertIsInstance(color, str)
            self.assertIsInstance(on, str)
            self.assertGreater(minimum, 0)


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

    def test_parchment_tokens_render_all_theme_blocks(self):
        profile = load_profile("parchment")
        blocks = [
            dict(_VARIABLE.findall(part))
            for part in render_tokens_css(profile).split(" color-scheme: ")[1:]
        ]
        self.assertEqual(len(blocks), 4)
        for block in blocks:
            self.assertIn("--paper", block)
            self.assertIn("--ink", block)
            self.assertIn("--accent", block)

        claude = BUILTIN_PRESETS["claude-editorial"]
        self.assertEqual(profile.brand, claude.brand)
        self.assertEqual(profile.layout, claude.layout)


if __name__ == "__main__":
    unittest.main()
