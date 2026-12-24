import unittest

import repo_atlas


class TestSmoke(unittest.TestCase):
    def test_version(self):
        self.assertTrue(bool(repo_atlas.__version__))
