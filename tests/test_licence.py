# SPDX-License-Identifier: GPL-2.0-only
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


class LicenceTest(unittest.TestCase):
    def test_every_source_file_has_the_spdx_line(self):
        files = sorted(p for d in ("shiplab", "tests") for p in (ROOT / d).rglob("*.py"))
        self.assertTrue(files)
        for path in files:
            with self.subTest(path=str(path.relative_to(ROOT))):
                self.assertEqual(path.read_text().splitlines()[0], "# SPDX-License-Identifier: GPL-2.0-only")
