import contextlib
import io
import os
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from repo_atlas import gif  # noqa: E402
from repo_atlas.cli import main  # noqa: E402
from repo_atlas.design import BUILTIN_PRESETS, load_profile  # noqa: E402
from repo_atlas.analyzer import analyze_repo  # noqa: E402
from repo_atlas.gif import (  # noqa: E402
    render_architecture_gif,
    render_flow_gif,
    select_flows,
)
from repo_atlas.models import Dependency, Flow, Module, RepoGraph  # noqa: E402

RENDERERS = (render_architecture_gif, render_flow_gif)


class Gif:
    """A strict decoder that composes every frame into full palette images."""

    def __init__(self, data):
        self.data, self.at = data, 0
        assert self.take(6) == b"GIF89a"
        self.width, self.height, flags, self.background, _ = struct.unpack(
            "<HHBBB", self.take(7))
        assert flags & 0x80
        table = self.take(3 * (2 << (flags & 7)))
        self.colors = [tuple(table[i:i + 3]) for i in range(0, len(table), 3)]
        self.loops, self.frames, self.delays = None, [], []
        canvas = bytearray([self.background]) * (self.width * self.height)
        clear = None
        while (kind := self.take(1)) != b"\x3b":
            if kind == b"\x21":
                label = self.take(1)
                blocks = self.blocks()
                if label == b"\xf9":
                    packed, delay, index = struct.unpack("<BHB", blocks[0])
                    clear = index if packed & 1 else None
                    self.delays.append(delay)
                elif label == b"\xff" and blocks[0] == b"NETSCAPE2.0":
                    self.loops = struct.unpack("<BH", blocks[1])[1]
                continue
            assert kind == b"\x2c", kind
            x, y, width, height, flags = struct.unpack("<HHHHB", self.take(9))
            assert not flags and x + width <= self.width and y + height <= self.height
            bits = self.take(1)[0]
            pixels = unlzw(b"".join(self.blocks()), bits)
            assert len(pixels) == width * height
            for row in range(height):
                start = (y + row) * self.width + x
                line = pixels[row * width:(row + 1) * width]
                if clear is not None:
                    old = canvas[start:start + width]
                    line = bytes(o if n == clear else n for o, n in zip(old, line))
                canvas[start:start + width] = line
            self.frames.append(bytes(canvas))
        assert self.at == len(data)

    def take(self, count):
        result = self.data[self.at:self.at + count]
        assert len(result) == count
        self.at += count
        return result

    def blocks(self):
        result = []
        while size := self.take(1)[0]:
            result.append(self.take(size))
        return result

    def positions(self, frame, color):
        """The (x, y) of every pixel of ``color``, an RGB tuple, in a frame."""
        index = self.colors.index(color)
        return {(i % self.width, i // self.width)
                for i, pixel in enumerate(self.frames[frame]) if pixel == index}


def unlzw(data, bits):
    clear, stop = 1 << bits, (1 << bits) + 1
    base = [bytes([i]) for i in range(clear)] + [b"", b""]
    table, size, previous = base[:], bits + 1, None
    output = bytearray()
    buffer = filled = 0
    stream = iter(data)
    while True:
        while filled < size:
            buffer |= next(stream) << filled
            filled += 8
        code = buffer & (1 << size) - 1
        buffer >>= size
        filled -= size
        if code == stop:
            assert next(stream, None) is None
            return bytes(output)
        if code == clear:
            table, size, previous = base[:], bits + 1, None
            continue
        if previous is None:
            entry = table[code]
        else:
            entry = table[code] if code < len(table) else previous + previous[:1]
            assert code <= len(table)
            if len(table) < 4096:
                table.append(previous + entry[:1])
                if len(table) == 1 << size and size < 12:
                    size += 1
        output += entry
        previous = entry


def rgb(color):
    return tuple(bytes.fromhex(color[1:]))


LIGHT = load_profile().light
ACCENT = rgb(LIGHT.accent)


def sample_graph():
    return RepoGraph(
        repo_root="/tmp/demo",
        modules=(
            Module("app.cli", "app/cli.py", "app", "entrypoint"),
            Module("app.db", "app/db.py", "app", "storage"),
            Module("app.models", "app/models.py", "app", "model"),
            Module("app.routes", "app/routes.py", "app", "controller"),
            Module("app.service", "app/service.py", "app", "service"),
            Module("tests.test_app", "tests/test_app.py", "tests", "other"),
        ),
        dependencies=tuple(Dependency(*edge) for edge in (
            ("app.cli", "app.routes"), ("app.db", "app.models"),
            ("app.models", "app.models"), ("app.models", "app.service"),
            ("app.routes", "app.service"), ("app.service", "app.db"),
            ("app.service", "app.models"), ("app.service", "gone"),
            ("tests.test_app", "app.cli"),
        )),
        flows=(
            Flow("cli_entrypoint", "main() (app.cli)", "app.cli", "app.cli:main",
                 ("app.cli:main", "app.service:run")),
            Flow("http_route", "GET /u/<id>", "app.routes", "app.routes:get",
                 ("app.routes:get", "app.service:load", "app.db:read")),
        ),
    )


def large_graph(modules=300, flows=60, steps=9):
    layers = gif._LAYERS
    names = [f"company.product.package{i % 7}.some_module_{i}" for i in range(modules)]
    return RepoGraph(
        repo_root="/tmp/large",
        modules=tuple(Module(name, f"{name}.py", "company", layers[min(i // 4, 5)])
                      for i, name in enumerate(names)),
        dependencies=tuple(sorted({
            Dependency(name, names[(i * k + k) % modules])
            for i, name in enumerate(names) for k in (2, 3, 5)})),
        flows=tuple(Flow("http_route", f"GET /{i}", names[i], f"{names[i]}:get",
                         tuple(f"{names[(i + k) % modules]}:step" for k in range(steps)))
                    for i in range(flows)),
    )


def short_graph(layers=("other",)):
    """One-letter modules that all depend on each other, within and across rows."""
    names = "abcdef"
    return RepoGraph(
        "", modules=tuple(Module(name, f"{name}.py", "", layers[i % len(layers)])
                          for i, name in enumerate(names)),
        dependencies=tuple(Dependency(a, b) for a in names for b in names if a != b))


class TestGif(unittest.TestCase):
    def test_animates_forever_in_the_colors_of_the_profile(self):
        for preset in (None, *BUILTIN_PRESETS):
            profile = preset and load_profile(preset)
            light = profile.light if profile else LIGHT
            for render in RENDERERS:
                with self.subTest(preset=preset, render=render.__name__):
                    image = Gif(render(sample_graph(), profile=profile))
                    self.assertEqual(image.loops, 0)
                    self.assertGreaterEqual(len(image.frames), 4)
                    self.assertGreater(len(set(image.frames)), 3)
                    self.assertEqual(len(image.delays), len(image.frames))
                    paper = image.colors.index(rgb(light.paper))
                    self.assertEqual(image.background, paper)
                    for corner in (0, image.width - 1, -image.width, -1):
                        self.assertEqual(image.frames[0][corner], paper)
                    self.assertGreater(
                        len({frozenset(image.positions(i, rgb(light.accent)))
                             for i in range(len(image.frames))}), 3)

    def test_same_bytes_in_another_process(self):
        code = ("import sys, hashlib; sys.path[:0] = sys.argv[1:]\n"
                "from tests.test_gif import *\n"
                "print([hashlib.sha256(r(g)).hexdigest() for r in RENDERERS "
                "for g in (sample_graph(), large_graph(60, 5))])")
        root = str(Path(__file__).resolve().parents[1])
        results = {subprocess.run(
            [sys.executable, "-B", "-c", code, _SRC, root], check=True, capture_output=True,
            env={**os.environ, "PYTHONHASHSEED": seed}).stdout for seed in ("1", "2")}
        self.assertEqual(len(results), 1)

    def test_small_and_empty_graphs(self):
        module = Module("one", "one.py", "", "entrypoint")
        flow = Flow("cli_entrypoint", "main", "one", "one:main")
        for graph in (RepoGraph(""), RepoGraph("", modules=(module,), flows=(flow,)),
                      RepoGraph("", flows=(flow, flow)),
                      RepoGraph("", modules=(Module("", "", "", "unheard-of"),))):
            for render in RENDERERS:
                with self.subTest(graph=graph, render=render.__name__):
                    image = Gif(render(graph))
                    self.assertGreaterEqual(len(image.frames), 4)
                    self.assertGreater(len(set(image.frames)), 1)
        with mock.patch.object(gif._Canvas, "box", autospec=True) as box:
            render_architecture_gif(RepoGraph(""))
            render_flow_gif(RepoGraph(""))
        self.assertEqual([call.args[4] for call in box.call_args_list],
                         ["No Python modules found", "No routes or CLI entrypoints detected"])

    def test_large_graph_is_bounded_and_says_so(self):
        graph = large_graph()
        for render, total in ((render_architecture_gif, 300), (render_flow_gif, 60)):
            with (self.subTest(render=render.__name__),
                  mock.patch.object(gif._Canvas, "header", autospec=True,
                                    side_effect=gif._Canvas.header) as header):
                started = time.perf_counter()
                data = render(graph)
                self.assertLess(time.perf_counter() - started, 15)
                note = header.call_args.args[2]
                shown = int(note.split()[0])
                self.assertGreater(shown, 10)
                self.assertRegex(note, rf"^{shown} of {total} \w+ shown, "
                                       rf"{total - shown} not shown$")
                image = Gif(data)
                self.assertLessEqual(max(image.width, image.height), 1600)
                self.assertLessEqual(len(image.frames), 60)

    def test_long_flow_ends_at_its_last_step(self):
        for steps in (12, 28, 29, 500):
            with self.subTest(steps=steps):
                flow = Flow("http_route", "GET /", "m", "m:f",
                            tuple(f"package.module{i}:function" for i in range(steps)))
                row = gif._flow_row(flow.label, flow.steps, 0, 28)
                self.assertEqual(len(row.boxes), min(steps, 28))
                self.assertEqual(row.boxes[-1][3], gif._shorten(flow.steps[-1]))
                if steps > 28:
                    self.assertEqual(row.boxes[-2][3], f"... {steps - 27} steps not shown")
                frames = gif._flow_frames(RepoGraph("", flows=(flow,)))
                self.assertLessEqual(len(frames), 60)
                self.assertLessEqual(max(frames[0][0].width, frames[0][0].height), 1600)


class TestArchitecture(unittest.TestCase):
    def plan(self, graph, columns=4):
        edges = {(d.source, d.target) for d in graph.dependencies if d.source != d.target
                 and "gone" not in (d.source, d.target)}
        return gif._plan(list(graph.modules), edges, columns)

    def test_layers_are_in_order(self):
        self.assertEqual([band[0] for band in self.plan(sample_graph()).bands],
                         ["entrypoint", "controller", "service", "model", "storage", "other"])

    def test_arrows_join_their_boxes_and_cross_none(self):
        for graph in (sample_graph(), large_graph(60), short_graph(),
                      short_graph(("entrypoint", "service", "model"))):
            plan = self.plan(graph)

            def touches(point, name):
                x, y = plan.boxes[name]
                # The whole width of a highlighted arrowhead, 4 pixels to each side.
                return (x <= point[0] - 4 and point[0] + 4 < x + plan.box_width
                        and point[1] in (y - 1, y + gif._BOX_HEIGHT))

            for (source, target), path in plan.paths.items():
                self.assertTrue(touches(path[0], source))
                self.assertTrue(touches(path[-1], target))
                for (x1, y1), (x2, y2) in zip(path, path[1:]):
                    self.assertTrue(x1 == x2 or y1 == y2)
                    for x, y in plan.boxes.values():
                        self.assertTrue(
                            max(x1, x2) < x or min(x1, x2) >= x + plan.box_width
                            or max(y1, y2) < y or min(y1, y2) >= y + gif._BOX_HEIGHT)

    def test_ranks_follow_dependencies_and_leave_tests_for_last(self):
        self.assertEqual(gif._ranks(sample_graph()), {
            "app.cli": 0, "app.routes": 1, "app.service": 2, "app.db": 3, "app.models": 3,
            "tests.test_app": 4})

    def test_highlights_spread_from_the_entrypoints(self):
        graph = sample_graph()
        image = Gif(render_architecture_gif(graph))
        lit = [image.positions(i, ACCENT) for i in range(len(image.frames))]
        plan = self.plan(graph)

        def names(frame):
            return {name for name, corner in plan.boxes.items() if corner in lit[frame]}

        self.assertEqual(names(0), {"app.cli"})
        self.assertEqual([names(i) for i in range(2, len(lit) - 1, 2)], [
            {"app.cli", "app.routes"}, {"app.routes", "app.service"},
            {"app.service", "app.db", "app.models"}, {"app.db", "app.models"},
            {"app.models", "app.service"}, {"tests.test_app", "app.cli"}])
        self.assertFalse(lit[-1])

    def test_test_modules_are_dropped_first(self):
        modules = [Module(f"{kind}{i:03}", "", "", "other")
                   for kind in ("app.m", "tests.test_") for i in range(200)]
        graph = RepoGraph("", modules=tuple(modules))
        with mock.patch.object(gif, "_fit", side_effect=gif._fit) as fit:
            gif._architecture_frames(graph)
        self.assertEqual([m.name for m in fit.call_args.args[0]], [m.name for m in modules])


class TestFlow(unittest.TestCase):
    def test_marker_travels_from_first_to_last_step(self):
        flow = sample_graph().flows[1]
        image = Gif(render_flow_gif(RepoGraph("", flows=(flow,))))
        boxes = gif._flow_row(flow.label, flow.steps, gif._HEADER + 8, 28).boxes
        reach = [max(x for x, _ in image.positions(i, ACCENT))
                 for i in range(len(image.frames))]
        self.assertEqual(reach, sorted(set(reach)))
        self.assertEqual(reach[0], boxes[0][0] + boxes[0][2] - 1)
        self.assertEqual(reach[-1], boxes[-1][0] + boxes[-1][2] - 1)

    @staticmethod
    def select(*flows):
        """Select from flows given as (module, *steps); each label is its position."""
        graph = RepoGraph("", flows=tuple(
            Flow("cli_entrypoint", str(i), module, steps[0], steps)
            for i, (module, *steps) in enumerate((f[0], *f[1:]) for f in flows)
            for steps in [tuple(steps)]))
        return [(int(flow.label), *flow.steps) for flow in select_flows(graph)]

    def test_flows_of_test_modules_are_left_out_unless_there_are_no_others(self):
        test, tool = ("tests.run", "tests.run:main"), ("tool", "tool:main")
        self.assertEqual(self.select(test, tool), [(1, "tool:main")])
        self.assertEqual(self.select(test), [(0, "tests.run:main")])

    def test_internal_helpers_are_left_out(self):
        self.assertEqual(
            self.select(("m", "m:_main", "m:_a", "m:b", "m:_C.d", "m:C._e", "m:C.__init__",
                         "_m:f", "m:__main__")),
            [(0, "m:_main", "m:b", "m:C.__init__", "_m:f", "m:__main__")])
        # Fewer than 2 steps would remain.
        self.assertEqual(self.select(("m", "m:main", "m:_a", "m:_b")),
                         [(0, "m:main", "m:_a", "m:_b")])

    def test_contained_flows_are_left_out(self):
        self.assertEqual(
            self.select(("a", "a:f", "a:g"), ("b", "b:f", "a:f", "a:_h", "a:g"),
                        ("c", "c:f", "a:f"), ("d", "c:f", "a:f", "a:_x"), ("e", "e:f")),
            [(1, "b:f", "a:f", "a:g"), (2, "c:f", "a:f"), (4, "e:f")])

    def test_image_shows_the_selected_flows_and_counts_the_others(self):
        flows = tuple(Flow("cli_entrypoint", label, module, steps[0], steps)
                      for label, module, steps in (
                          ("one", "m", ("m:main", "m:_x", "m:y")), ("two", "m", ("m:y",)),
                          ("three", "tests.t", ("tests.t:main",))))
        graph = RepoGraph("", flows=flows)
        with (mock.patch.object(gif, "_flow_row", side_effect=gif._flow_row) as row,
              mock.patch.object(gif._Canvas, "header", autospec=True,
                                side_effect=gif._Canvas.header) as header):
            render_flow_gif(graph)
        self.assertEqual([call.args[:2] for call in row.call_args_list],
                         [("one", ("m:main", "m:y"))])
        self.assertEqual(header.call_args.args[2], "1 of 3 flows shown, 2 not shown")
        self.assertEqual(graph.flows, flows)

    def test_repo_atlas_itself(self):
        graph = analyze_repo(Path(_SRC).parent)
        selected = select_flows(graph)
        self.assertFalse([flow for flow in selected if gif._is_test(flow.module)])
        wanted = ["repo_atlas.analyzer:analyze_repo", "repo_atlas.render:render_markdown",
                  "repo_atlas.render:render_html"]
        self.assertTrue(any(
            flow.steps[0] == "repo_atlas.__main__:__main__"
            and [step for step in flow.steps if step in wanted] == wanted
            for flow in selected))
        # Alternatives stay in source order, which is not the order of their names.
        self.assertEqual([flow.label.partition(": ")[2] for flow in selected][:4],
                         ["_analyze", "_init_profile", "_export_style", "_check_style"])


class TestDrawing(unittest.TestCase):
    def test_every_printable_ascii_character_has_its_own_glyph(self):
        self.assertEqual("".join(gif._GLYPHS), "".join(map(chr, range(32, 127))))
        self.assertEqual(len(set(gif._GLYPHS.values())), 95)

    def test_labels(self):
        self.assertEqual(gif._shorten("a\n b\u00e9\u4e2d\ud800\x00"), "a b????")
        self.assertEqual(gif._shorten("x" * 28), "x" * 28)
        short = gif._shorten("company.product.package.module:Class.method")
        self.assertEqual(short, "compan...module:Class.method")
        self.assertEqual(len(short), 28)
        self.assertEqual(gif._shorten("tests.test_render_cli:__main__"),
                         "tests...render_cli:__main__")

    def test_colors(self):
        white = (255, 255, 255)
        for color, expected in (
            ("#abc", (170, 187, 204)), ("#00000080", (127, 127, 127)),
            ("rgb(1, 2, 3)", (1, 2, 3)), ("rgba(0 0 0 / 50%)", (128, 128, 128)),
            ("rgb(100%, 0%, 0%)", (255, 0, 0)), ("rgba(0, 0, 0, .0)", white),
        ):
            self.assertEqual(gif._rgb(color, white), expected, color)
        profile = load_profile()
        profile = replace(profile, light=replace(profile.light, paper="#abc"))
        self.assertEqual(Gif(render_flow_gif(RepoGraph(""), profile=profile)).colors[0],
                         (170, 187, 204))

    def test_lzw_round_trip(self):
        noise, state = bytearray(), 1
        for _ in range(60000):
            state = state * 1103515245 + 12345 & 0x7FFFFFFF
            noise.append(state >> 16 & 15)
        runs = b"".join(bytes([n & 3]) * (1 + n * n) for n in noise[:20000])
        cases = [b"\x00", b"\x01\x02", bytes(3_000_000), bytes(noise), runs]
        # Ends at every table size around the code width changes.
        cases += [bytes(noise[:n]) for n in range(1, 700)]
        for case in cases:
            self.assertTrue(unlzw(gif._lzw(case), 4) == case, len(case))


class TestCli(unittest.TestCase):
    def test_gif_option(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, plain, animated = (Path(tmp) / name for name in ("repo", "a", "b"))
            repo.mkdir()
            (repo / "main.py").write_text(
                "def work():\n    pass\n\ndef main():\n    work()\n", encoding="utf-8")
            preset = list(BUILTIN_PRESETS)[-1]
            for out, options in ((plain, []), (animated, ["--gif"])):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(
                        main([str(repo), "--out", str(out), "--design", preset, *options]), 0)
            before = {path.name: path.read_bytes() for path in plain.iterdir()}
            after = {path.name: path.read_bytes() for path in animated.iterdir()}
        self.assertEqual(set(before), {"graph.json", "report.md", "report.html"})
        images = [Gif(after.pop(name)) for name in ("architecture.gif", "flow.gif")]
        self.assertEqual(after, before)
        for image in images:
            self.assertEqual(image.colors[0], rgb(load_profile(preset).light.paper))


if __name__ == "__main__":
    unittest.main()
