"""Lets ``python -m unittest discover -s tests`` run without Atlas being installed.

Without ``-t .``, discovery does not import the ``tests`` package, which puts the code of
this checkout on the path. This module does, and its name sorts before all others, so it is
loaded first.
"""

import unittest
from pathlib import Path

import tests


class TestCheckout(unittest.TestCase):
    def test_atlas_is_from_this_checkout(self):
        import atlas

        root = Path(tests.__file__).resolve().parents[1]
        self.assertEqual(Path(atlas.__file__).resolve().parent, root / "src" / "atlas")

    def test_this_module_is_loaded_first(self):
        names = sorted(path.name for path in Path(__file__).parent.glob("test*.py"))
        self.assertEqual(names[0], Path(__file__).name)
