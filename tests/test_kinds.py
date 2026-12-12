# SPDX-License-Identifier: GPL-2.0-only
import unittest

from shiplab import kinds


class KindsTest(unittest.TestCase):
    def test_every_kind_module_loads(self):
        loaded = kinds.load()
        for name, kind in loaded.items():
            self.assertEqual(kind.name, name)
            self.assertIn(name, kinds.PLANNED, "a new kind is listed in PLANNED and the README")
            self.assertTrue(callable(kind.run))

    def test_the_planned_kinds_are_dares_routes(self):
        self.assertEqual(set(kinds.PLANNED), {"render", "ship", "front", "graphic", "turn", "part", "tripo"})
