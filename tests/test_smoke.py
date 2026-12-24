import unittest

import atlas


class TestSmoke(unittest.TestCase):
    def test_version(self):
        self.assertTrue(bool(atlas.__version__))
