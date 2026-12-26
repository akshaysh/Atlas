"""What several test modules share."""

import contextlib
import ctypes
import io
import json
import re
import struct
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

from atlas.analysis.models import Dependency, Flow, Module, RepoGraph
from atlas.cli import main
from atlas.output.design import BUILTIN_PRESETS
from atlas.output.layout_check import check_layout
from atlas.output.style_lint import lint_artifact

EVIL = "<script>alert('x')</script>\"&"

ROOT = Path(__file__).resolve().parents[1]
# What plain ``atlas <repo>`` prints to stderr, as the tests run without a runtime config.
NO_CONFIG_NOTICE = "atlas: notice: no runtime.toml found; using the defaults\n"


class TempDirCase(unittest.TestCase):
    """Gives each test an empty folder, ``self.root``."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()


def write_files(root, files):
    """Write ``files``, a dict from path to text, below ``root``."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def run_cli(*argv):
    """The exit status of ``atlas`` with ``argv``, and what it printed to stdout and stderr."""
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        status = main([str(arg) for arg in argv])
    return status, stdout.getvalue(), stderr.getvalue()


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

    def having(self, key):
        """The attributes of each tag that has ``key``."""
        return [attrs for _, attrs in self.tags if key in attrs]


def drawing(panel):
    """The <svg> of a panel, parsed."""
    match = re.search(r"<svg.*?</svg>", panel, re.DOTALL)
    assert match is not None
    return ElementTree.fromstring(match[0])


def of_class(root, name):
    return [item for item in root.iter() if name in item.get("class", "").split()]


def corners(path):
    numbers = [float(number) for number in re.findall(r"-?[\d.]+", path.get("d"))]
    return list(zip(numbers[::2], numbers[1::2], strict=True))


class PanelCase(unittest.TestCase):
    """Checks a rendered diagram panel for escaping, theme purity, style lint and layout."""

    def check_panel(self, panel, *, strict=True):
        parsed = Page(panel)
        self.assertEqual(parsed.open, [])
        self.assertEqual(panel.count('class="legend-bar"'), 1)
        self.assertNotRegex(panel, r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsl")
        self.assertNotRegex(panel, r"(?i)shadow|filter|https?:|url\(|@import|<script|writing-mode")
        for profile in BUILTIN_PRESETS.values():
            self.assertEqual(lint_artifact(panel, profile), [])
        report = check_layout(panel)
        self.assertTrue(report.valid, report.issues)
        if strict:
            self.assertEqual(report.issues, ())
        return parsed


def make_reparse_point(path, tag):
    """Turn a file into a reparse point that, unlike a link, stands for no other file."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = ctypes.c_void_p
    # GENERIC_WRITE, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS
    handle = ctypes.c_void_p(
        kernel.CreateFileW(str(path), 0x40000000, 0, None, 3, 0x02200000, None)
    )
    data = struct.pack("<IHH4s", tag, 4, 0, b"test")
    try:
        if not kernel.DeviceIoControl(  # FSCTL_SET_REPARSE_POINT
            handle, 0x900A4, data, len(data), None, 0, ctypes.byref(ctypes.c_ulong()), None
        ):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(handle)


# -- The example repository -------------------------------------------------

EXAMPLES = Path(__file__).resolve().parent / "fixtures"


# An invented online bookshop, as the analyzer would read it. Each line has a
# file, "*" if a flow starts in it, its number of lines and the files it imports.
BOOKSHOP = """
__init__ 4:
__main__* 12: app
app* 380: catalog/search checkout/basket checkout/order payments/gateway mail/outbox
    catalog/books db/orders tools/log
catalog/__init__ 20: catalog/books catalog/search
catalog/books 310: db/session tools/money
catalog/reviews 140: catalog/books db/session tools/text
catalog/search 260: catalog/books db/session tools/text
checkout/__init__ 25: checkout/basket checkout/order
checkout/basket 220: catalog/books catalog/search checkout/coupons db/session settings tools/money
checkout/coupons 90: catalog/books tools/money
checkout/order 480: catalog/books checkout/basket checkout/totals db/orders mail/outbox
    payments/gateway settings shipping/parcels shipping/rates tools/log
checkout/totals 185: catalog/books checkout/basket checkout/coupons shipping/rates
    tools/money
db/__init__ 15: db/orders db/session
db/orders 205: db/session tools/clock
db/session 130: settings
mail/__init__ 10: mail/outbox
mail/outbox* 175: db/session mail/templates settings tools/log
mail/templates 95: tools/money tools/text
payments/__init__ 18: payments/gateway payments/refunds
payments/cards 240: settings tools/log
payments/gateway 350: db/orders payments/cards settings tools/log tools/money
payments/invoices 160: catalog/books checkout/totals mail/templates shipping/parcels tools/money
payments/refunds 210: catalog/books checkout/order checkout/totals db/orders mail/outbox
    payments/cards payments/gateway shipping/parcels tools/log
settings 60:
shipping/__init__ 12: shipping/parcels shipping/rates
shipping/labels* 150: mail/templates shipping/parcels tools/text
shipping/parcels 230: db/orders shipping/rates
shipping/rates 115: settings tools/money
tools/__init__ 5:
tools/clock 30:
tools/log 55: tools/clock
tools/money 85:
tools/text 70:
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


def bookshop():
    files, flows, lines = {}, [], {}
    for line in BOOKSHOP.strip().replace("\n    ", " ").splitlines():
        head, _, targets = line.partition(":")
        path, count = head.split()
        if path.endswith("*"):
            path = path[:-1]
            flows.append(f"{path}.py")
        files[f"{path}.py"] = [f"{target}.py" for target in targets.split()]
        lines[f"{path}.py"] = int(count)
    return make_graph(
        files,
        root="src/bookshop/",
        package="bookshop",
        flows=flows,
        lines=lines,
        extra=(Module("tests.test_x", "tests/test_x.py", "tests", "other"),),
    )


def example(name):
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


def spec(*areas, **extra):
    """An areas file: each area is (name, paths) or (name, paths, foundation)."""
    return {
        "scope": "pkg",
        "areas": [dict(zip(("name", "paths", "foundation"), area, strict=False)) for area in areas],
        **extra,
    }
