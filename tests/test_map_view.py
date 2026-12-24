import json
import random
import re
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
for _path in (str(_ROOT / "src"), str(_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from repo_atlas.analyzer import analyze_repo  # noqa: E402
from repo_atlas.design import load_profile, render_tokens_css  # noqa: E402
from repo_atlas.map_view import _shorten, _shorten_path, layout_map, render_map  # noqa: E402
from repo_atlas.models import Module, RepoGraph  # noqa: E402
from repo_atlas.render import render_html  # noqa: E402
from repo_atlas.style_lint import lint_artifact  # noqa: E402
from repo_atlas.system_map import build_map  # noqa: E402
from tests.test_system_map import example, make_graph, runewright, spec  # noqa: E402

HOSTILE = '<img src=x onerror="alert(1)">&\''


def runewright_map(**kwargs):
    return build_map(
        runewright(), areas=example("areas.json"), story=example("story.json"), **kwargs
    )


def nine_areas(seed=0, *, story=False, foundations=0):
    """A map of 9 areas with 5 listed files each and random connections."""
    rng = random.Random(seed)
    names = [f"area_{i}" for i in range(9)]
    files = {
        f"{name}/file_{j}.py": [
            f"{other}/file_{rng.randrange(5)}.py"
            for other in names
            if other != name and rng.random() < 0.15 + 0.5 * (other > name)
        ]
        for name in names
        for j in range(5)
    }
    areas = spec(*((name, [f"{name}/"], i >= 9 - foundations) for i, name in enumerate(names)))
    told = {
        "focus": names[4],
        "sentence": "What it is for.",
        "bands": [{"id": c, "name": f"Band {c}", "note": "note " * 20} for c in "abc"],
        "areas": [
            {"name": name, "band": "abc"[rng.randrange(3)], "role": "role " * 10} for name in names
        ],
    }
    return build_map(make_graph(files), areas=areas, story=told if story else None, expand=names)


def cards_of(layout):
    return {card["area"]: card for card in layout["cards"]}


def segments(line):
    return list(zip(line["points"], line["points"][1:], strict=False))


def footer(text):
    return re.search(r"<b>Left out\.</b> (.*?)</p>", text)[1]


class Page(HTMLParser):
    """Checks that tags are balanced, and collects text and attributes."""

    def __init__(self, text):
        super().__init__()
        self.open, self.tags, self.text = [], [], []
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_endtag(self, tag):
        assert self.open.pop() == tag, tag

    def handle_data(self, data):
        self.text.append(data)


class TestLayout(unittest.TestCase):
    def check(self, system_map):
        result = layout_map(system_map)
        layout = result.to_dict()
        cards, width, height = layout["cards"], layout["width"], layout["height"]
        self.assertEqual(sorted(c["area"] for c in cards), sorted(a.name for a in system_map.areas))
        self.assertEqual(width, 1440)
        for card in cards:
            for key in ("x", "y", "width", "height"):
                self.assertEqual(card[key] % 4, 0)
            self.assertGreaterEqual(card["x"], 240)  # clear of the band names
            self.assertLessEqual(card["x"] + card["width"], width)
            self.assertLessEqual(card["y"] + card["height"], height)
        for i, a in enumerate(cards):
            for b in cards[i + 1 :]:
                self.assertFalse(
                    a["x"] < b["x"] + b["width"]
                    and b["x"] < a["x"] + a["width"]
                    and a["y"] < b["y"] + b["height"]
                    and b["y"] < a["y"] + a["height"],
                    (a, b),
                )
                if a["y"] == b["y"]:
                    self.assertEqual(a["height"], b["height"])

        # Each part as a rectangle, with the space that the widest line takes.
        parts = []
        for index, line in enumerate(layout["lines"]):
            for (x1, y1), (x2, y2) in segments(line):
                self.assertTrue((x1 == x2) != (y1 == y2), line)
                parts.append((index, x1 == x2, min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)))
        labels = []
        for index, line in enumerate(result.lines):
            x, y = line.label
            wide = 8 * len(str(line.imports))
            down = line.points[-1][0] == line.points[-2][0]
            left = x if down else x - wide // 2
            labels.append((index, left, y - 7, left + wide, y + 7))
        for index, _, left, top, right, bottom in parts:
            self.assertTrue(0 <= left and right <= width and 0 <= top and bottom <= height)
            for card in cards:
                self.assertFalse(
                    left < card["x"] + card["width"]
                    and right > card["x"]
                    and top < card["y"] + card["height"]
                    and bottom > card["y"],
                    card,
                )
            for other, x1, y1, x2, y2 in labels:
                if other != index:
                    self.assertFalse(
                        left - 2.5 < x2
                        and right + 2.5 > x1
                        and top - 2.5 < y2
                        and bottom + 2.5 > y1,
                        (index, other),
                    )
        for i, (index, vertical, *a) in enumerate(parts):
            for other, also_vertical, *b in parts[i + 1 :]:
                if index != other and vertical == also_vertical:
                    along, across = (1, 0) if vertical else (0, 1)
                    self.assertFalse(
                        abs(a[across] - b[across]) < 5
                        and a[along] <= b[along + 2]
                        and b[along] <= a[along + 2],
                        (a, b),
                    )
        for i, (_, *a) in enumerate(labels):
            for _, *b in labels[i + 1 :]:
                self.assertFalse(a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3])

        drawn = {(c.source, c.target): c.imports for c in system_map.connections if c.drawn}
        shown = {
            (s, t) for line in layout["lines"] for s in line["sources"] for t in line["targets"]
        }
        self.assertLessEqual(set(drawn), shown)
        self.assertEqual(sum(drawn.values()), sum(line["imports"] for line in layout["lines"]))
        self.assertEqual(json.loads(json.dumps(layout)), layout)
        return layout

    def test_runewright_and_repo_atlas(self):
        for options in ({}, {"detail": "standard"}, {"expand": ["Run loop"]}):
            self.check(runewright_map(**options))
        self.check(build_map(runewright(), detail="standard"))
        self.check(build_map(analyze_repo(_ROOT), detail="standard"))

    def test_nine_areas_with_five_files_each(self):
        for seed in range(60):
            with self.subTest(seed=seed):
                system_map = nine_areas(seed, story=seed % 2, foundations=seed % 6)
                self.assertEqual({len(a.files) for a in system_map.areas}, {5})
                self.check(system_map)

    def test_lines_end_one_pixel_short_of_a_card(self):
        graph = make_graph({"a.py": ["b.py"], "b.py": ()})
        layout = self.check(build_map(graph))
        self.assertEqual(
            [(line["sources"], line["targets"], line["imports"]) for line in layout["lines"]],
            [(["a.py"], ["b.py"], 1)],
        )
        cards = cards_of(layout)
        (_, start), (_, tip) = layout["lines"][0]["points"]
        self.assertEqual(start, cards["a.py"]["y"] + cards["a.py"]["height"])
        self.assertEqual(tip, cards["b.py"]["y"] - 1)

    def test_a_tangle_in_one_row_has_a_frame_that_joins_its_lines(self):
        layout = self.check(runewright_map())
        lines = {
            (tuple(line["sources"]), tuple(line["targets"])): line["imports"]
            for line in layout["lines"]
        }
        pair = ("Run loop", "Vendor review")
        self.assertEqual(
            lines,
            {
                (("Command line",), pair): 4,
                (pair, ("Work contract",)): 5,
                (pair, ("AI vendor adapters",)): 10,
                (pair, ("Independent checks",)): 2,
                (pair[:1], pair[1:]): 1,
                (pair[1:], pair[:1]): 2,
                (("AI vendor adapters",), ("Independent checks",)): 1,
            },
        )
        (frame,) = layout_map(runewright_map()).frames
        for name in pair:
            card = cards_of(layout)[name]
            self.assertTrue(frame.x < card["x"] and frame.y < card["y"])
            self.assertLess(card["x"] + card["width"], frame.x + frame.width)
            self.assertLess(card["y"] + card["height"], frame.y + frame.height)
        text = render_map(runewright_map())
        self.assertEqual(text.count("</svg>Tangled"), 1)

    def test_a_tangle_in_two_rows_marks_each_card(self):
        graph = make_graph({"a.py": ["b.py"], "b.py": ["a.py"], "c.py": ()})
        story = {
            "bands": [{"id": "x", "name": "X"}, {"id": "y", "name": "Y"}],
            "areas": [{"name": n, "band": b} for n, b in (("a", "x"), ("b", "y"), ("c", "y"))],
        }
        system_map = build_map(graph, areas=spec(*((n, [f"{n}.py"]) for n in "abc")), story=story)
        self.check(system_map)
        self.assertEqual(layout_map(system_map).frames, ())
        self.assertEqual(render_map(system_map).count("</svg>Tangled"), 2)

    def test_foundations_stand_last(self):
        for system_map in (
            runewright_map(),
            build_map(runewright()),
            nine_areas(1, story=True, foundations=5),
        ):
            layout = self.check(system_map)
            self.assertTrue(system_map.foundations)
            tops = {name: card["y"] for name, card in cards_of(layout).items()}
            lowest = max((y for name, y in tops.items() if name not in system_map.foundations))
            self.assertTrue(all(tops[name] > lowest for name in system_map.foundations))

    def test_space_closes_up_and_cards_grow(self):
        graph = make_graph({"a.py": (), "b.py": ()})
        areas = spec(("A", ["a.py"]), ("B", ["b.py"]))
        plain = layout_map(build_map(graph, areas=areas))
        told = layout_map(build_map(graph, areas=areas, story={"sentence": "word " * 30}))
        self.assertGreater(told.cards[0].y, plain.cards[0].y)
        self.assertGreater(told.height, plain.height)
        opened = cards_of(layout_map(runewright_map(expand=["Run loop"])).to_dict())
        closed = cards_of(layout_map(runewright_map()).to_dict())
        self.assertGreater(opened["Vendor review"]["height"], closed["Vendor review"]["height"])

    def test_empty_map(self):
        system_map = build_map(RepoGraph("/tmp/empty"))
        self.assertEqual(self.check(system_map)["cards"], [])
        self.assertIn("No Python files to show", render_map(system_map))


class TestContent(unittest.TestCase):
    def test_everything_is_shown_or_stated(self):
        for system_map in (
            runewright_map(detail="standard"),
            nine_areas(2, story=True),
            nine_areas(3, foundations=2),
            build_map(runewright()),
        ):
            text = render_map(system_map)
            page = Page(text)
            self.assertEqual(page.open, [])
            titles = [attrs["title"] for _, attrs in page.tags if "title" in attrs]
            for area in system_map.areas:
                self.assertIn(area.name, titles)
                for file in area.files:
                    self.assertIn(file.path, titles)
                    self.assertIn(f"<span>{file.lines:,}</span></li>", text)
                if area.more:
                    self.assertIn(f"+{area.more} more", text)
            left_out = footer(text)
            self.assertIn(f"Files outside the map: {system_map.left_out_files}.", left_out)
            into = 0
            for c in system_map.connections:
                named = f"{c.source} to {c.target} ({c.imports})" in left_out
                self.assertEqual(named, not c.drawn and c.target not in system_map.foundations)
                into += c.imports if c.target in system_map.foundations else 0
            self.assertIn(f"Imports into foundations: {into}.", left_out)

    def test_words_of_the_example(self):
        text = render_map(runewright_map())
        for label in (
            "From Command line to Run loop and Vendor review, 4 imports",
            "From Run loop to Vendor review, 1 import",
            "From AI vendor adapters to Independent checks, 1 import",
        ):
            self.assertIn(f'aria-label="{label}"', text)
        for words in (
            "controller/ · 5 files · 1,680 lines",
            "2 paths · 2 files · 439 lines",
            "used by 5 of 7",
            "used by 6 of 7",
            "Where a run starts",
            "8 areas, 37 files, 7,819 lines",
            "Command line to Work contract (2)",
        ):
            self.assertIn(words, text)
        self.assertEqual(text.count('class="at card focus"'), 1)
        self.assertEqual(text.count("<li>"), 0)
        weights = re.findall(r'class="line (w\d)[^>]*, (\d+) imports?"', text)
        self.assertEqual(
            {(w, int(n)) for w, n in weights},
            {("w1", 1), ("w1", 2), ("w2", 4), ("w2", 5), ("w3", 10)},
        )

    def test_long_text_is_shortened_in_the_middle(self):
        long = "first" + "x" * 80 + "last"
        files = {f"{long}/{long}_{i}.py": () for i in range(2)}
        graph = make_graph(files)
        areas = spec((long, [f"{long}/"]))
        text = render_map(build_map(graph, areas=areas, expand=[long]))
        self.assertRegex(text, r'<h4 class="name" title="firstx+last">firstx+…x+last</h4>')
        self.assertRegex(text, r'title="firstx+last/firstx+last_0.py">first[^<]*…[^<]*last_0.py<')

    def test_text_is_shortened_between_words(self):
        text = "Runs deterministic checks, in a worktree of its own, and reports"
        words = set(re.findall(r"\w+", text))
        for start in (0.5, 1):
            for width in range(5, len(text)):
                short = _shorten(text, lambda t, width=width: len(t) <= width, start)
                with self.subTest(short):
                    self.assertLessEqual(len(short), width)
                    self.assertEqual(short.count("…"), 1)
                    self.assertLessEqual(set(re.findall(r"\w+", short)), words)
        self.assertEqual(
            _shorten(text, lambda t: len(t) <= 30, 1), "Runs deterministic checks, in…"
        )
        self.assertEqual(_shorten(text, lambda t: len(t) <= 28, 1), "Runs deterministic checks…")
        self.assertEqual(
            _shorten(text, lambda t: len(t) <= 40), "Runs deterministic checks, … and reports"
        )
        # A first word that just fits is whole, without room for an ellipsis.
        for start in (0.5, 1):
            self.assertEqual(_shorten("Runs checks", lambda t: len(t) <= 4, start), "Runs")
            self.assertEqual(_shorten("Runs, checks", lambda t: len(t) <= 4, start), "Runs")
        # Only a word that has no room by itself is cut.
        self.assertEqual(_shorten("x" * 20 + " y", lambda t: len(t) <= 9, 1), "x" * 8 + "…")
        self.assertEqual(_shorten("x" * 20, lambda t: len(t) <= 9), "x" * 4 + "…" + "x" * 4)
        self.assertEqual(_shorten("abc", lambda t: False), "…")
        # A path keeps the end of its file name, also if there are spaces in it.
        self.assertTrue(_shorten_path("my files/" + "a" * 30 + " b.py", 144).endswith("a b.py"))

    def test_the_hint_of_a_card_ends_at_a_word(self):
        doc = (
            "Coordinates deterministic verification throughout independent worktree "
            "checkouts and afterwards summarizes everything"
        )
        system_map = build_map(make_graph({"a.py": (), "b.py": ()}))
        for start in range(len(doc.split())):
            hint = " ".join(doc.split()[start:] + doc.split()[:start])
            text = render_map(system_map, {"a.py": hint})
            shown = re.search(r'<p class="role hint"[^>]*>([^<]*)</p>', text)[1]
            self.assertTrue(shown.endswith("…"))
            self.assertTrue(f"{hint} ".startswith(f"{shown[:-1]} "), shown)

    def test_hostile_names_are_escaped(self):
        graph = RepoGraph(
            f"/tmp/{HOSTILE}",
            modules=tuple(
                Module(f"{HOSTILE}{i}", f"{folder}/{HOSTILE}{i}.py", "", "other")
                for i, folder in enumerate((HOSTILE.replace("/", ""), "b"))
            ),
        )
        story = {
            "subject": HOSTILE,
            "sentence": HOSTILE,
            "focus": HOSTILE,
            "bands": [{"id": "x", "name": "<b>'\"", "note": HOSTILE}],
            "areas": [{"name": HOSTILE, "role": HOSTILE, "band": "x"}],
        }
        areas = {"scope": ".", "areas": [{"name": HOSTILE, "paths": [f"{HOSTILE}/", "b/"]}]}
        for system_map in (
            build_map(graph, expand=[HOSTILE]),
            build_map(graph, areas=areas, story=story, expand=HOSTILE),
        ):
            page = Page(render_map(system_map))
            self.assertEqual(page.open, [])
            self.assertNotIn("img", {tag for tag, _ in page.tags})
            self.assertFalse(any("onerror" in attrs for _, attrs in page.tags))
            self.assertIn(HOSTILE, [attrs.get("title") for _, attrs in page.tags])

    def test_same_text_on_every_run(self):
        self.assertEqual(render_map(runewright_map()), render_map(runewright_map()))


class TestProfiles(unittest.TestCase):
    def test_profiles_change_only_the_values_of_variables(self):
        system_map = runewright_map(detail="standard")
        fragment = render_map(system_map)
        with tempfile.TemporaryDirectory() as tmp:
            partial = Path(tmp, "accent.json")
            partial.write_text(json.dumps({"light": {"accent": "#123456"}}), encoding="utf-8")
            profiles = [
                load_profile(spec) for spec in ("yggdrasil", "parchment", "cool-editorial", partial)
            ]
        for profile in profiles:
            report = render_html(runewright(), profile=profile, system_map=system_map)
            self.assertIn(fragment, report)
            self.assertEqual(lint_artifact(report, profile), [])

    def test_no_literal_color_font_or_line_width(self):
        text = render_map(runewright_map(detail="standard"))
        css = re.search(r"<style>(.*?)</style>", text, re.DOTALL)[1]
        self.assertNotRegex(text, r"#[0-9a-fA-F]{3}|(?:rgb|hsl)a?\(|https?:|url\(")
        tokens = render_tokens_css(load_profile())
        for name in re.findall(r"var\(([^)]*)\)", text):
            self.assertIn(f"  {name}: ", tokens)
        for prop, value in re.findall(
            r"[\s{](color|background|fill|stroke|stroke-width|border|border-top"
            r"|border-color|border-radius|font-family):\s*([^;}]+)",
            css,
        ):
            rest = re.sub(r"var\([^)]*\)", "", value).split()
            self.assertLessEqual(set(rest), {"none", "solid", "dashed"}, (prop, value))
        for value in re.findall(r"[\s{]font:\s*([^;}]+)", css):
            self.assertRegex(value, r"^inherit$|var\(--font-(?:body|mono|display)\)$")

    def test_the_legend_names_no_color(self):
        words = " ".join(Page(render_map(runewright_map(detail="standard"))).text).lower()
        self.assertNotRegex(
            words.partition("how to read it")[2],
            r"\b(green|gold|amber|red|blue|gr[ae]y|teal|terracotta)\b",
        )


if __name__ == "__main__":
    unittest.main()
