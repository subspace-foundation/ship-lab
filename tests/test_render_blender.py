# SPDX-License-Identifier: GPL-2.0-only
"""Renders through the API with real Blender (SHIPLAB_BLENDER), on the kit's own test fighter.

Skipped where Blender isn't set up, unless SHIPLAB_REQUIRE_BLENDER=1 (CI's Blender job), where that fails.
"""

import base64
import os
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from shiplab import kinds, render
from shiplab.errors import Refused
from shiplab.jobs import Jobs
from shiplab.paid import Gate

FIGHTER = Path(__file__).resolve().parent.parent / "vendor" / "ship_kit" / "examples" / "test-fighter.glb"
REQUIRED = os.environ.get("SHIPLAB_REQUIRE_BLENDER") == "1"


def pixels(png: bytes) -> tuple[int, int, bytes]:
    """(width, height, RGBA bytes) of an 8-bit RGBA PNG."""
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, width = 8, b"", 0
    while pos < len(png):
        length, kind = struct.unpack(">I4s", png[pos : pos + 8])
        data = png[pos + 8 : pos + 8 + length]
        if kind == b"IHDR":
            width, height, depth, colour = struct.unpack(">IIBB", data[:10])
            assert (depth, colour) == (8, 6), "RGBA, 8 bits"
        elif kind == b"IDAT":
            idat += data
        pos += 12 + length
    raw, stride, out, prev = zlib.decompress(idat), width * 4, bytearray(), bytearray(width * 4)
    for y in range(height):
        f, row = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1 : (y + 1) * (stride + 1)])
        for i in range(stride):
            a = row[i - 4] if i >= 4 else 0
            b, c = prev[i], prev[i - 4] if i >= 4 else 0
            if f == 1:
                row[i] = (row[i] + a) & 255
            elif f == 2:
                row[i] = (row[i] + b) & 255
            elif f == 3:
                row[i] = (row[i] + (a + b) // 2) & 255
            elif f == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                row[i] = (row[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        out += row
        prev = row
    return width, height, bytes(out)


def frame(png: bytes, n: int, size: int = 36) -> list[int]:
    """Frame n (of 40, 10 across) of a sheet, as RGBA values."""
    width, _, data = pixels(png)
    x0, y0 = (n % 10) * size, (n // 10) * size
    values = []
    for y in range(y0, y0 + size):
        start = (y * width + x0) * 4
        values += data[start : start + size * 4]
    return values


def difference(a: list[int], b: list[int]) -> float:
    return sum(abs(x - y) for x, y in zip(a, b, strict=True)) / len(a)


@unittest.skipUnless(render.blender_path() or REQUIRED, "no Blender here (set SHIPLAB_BLENDER)")
class RealBlenderTest(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(render.blender_path(), "SHIPLAB_REQUIRE_BLENDER=1 but SHIPLAB_BLENDER isn't Blender")
        self.jobs = Jobs(kinds.load(), Gate(env={}), submit=lambda fn, *a: fn(*a))

    def job(self, model: bytes = None, **options) -> dict:
        model = FIGHTER.read_bytes() if model is None else model
        body = {"kind": "render", "format": "glb", "model": base64.b64encode(model).decode(), **options}
        return self.jobs.get(self.jobs.start(body))

    def sheet(self, view: dict, *keys) -> bytes:
        self.assertEqual(view["state"], "done", view)
        value = view["result"]
        for key in keys:
            value = value[key]
        return base64.b64decode(value)

    def test_the_fighter_and_a_team_colour(self):
        view = self.job(tints={"red": "#e04040"})
        base, red = self.sheet(view, "sheet"), self.sheet(view, "tints", "red", "sheet")
        for png in (base, red):
            self.assertEqual(render.png_size(png), (360, 144))
            for n in (0, 13, 39):
                self.assertGreater(sum(frame(png, n)[3::4]), 255 * 50, f"frame {n} shows the ship")
        self.assertGreater(difference(frame(base, 0), frame(red, 0)), 1, "the red one is another colour")

    def test_a_chosen_front_is_frame_0(self):
        plain, turned = self.sheet(self.job(), "sheet"), self.sheet(self.job(front=10), "sheet")
        same = difference(frame(turned, 0), frame(plain, 10))
        other = difference(frame(turned, 0), frame(plain, 0))
        self.assertLess(same, other / 4, (same, other))

    def test_the_roll_sheet(self):
        roll = self.sheet(self.job(roll=True), "roll")
        self.assertEqual(render.png_size(roll), (360, 1440))
        width, height, data = pixels(roll)
        self.assertGreater(sum(data[3::4]), 255 * 50 * 400, "every frame shows the ship")

    def test_a_model_without_meshes(self):
        doc = b'{"asset":{"version":"2.0"},"scenes":[{"nodes":[]}],"scene":0}'
        doc += b" " * (-len(doc) % 4)
        glb = b"glTF" + struct.pack("<II", 2, 20 + len(doc)) + struct.pack("<II", len(doc), 0x4E4F534A) + doc
        with self.assertLogs("shiplab.render", "WARNING"):
            view = self.job(glb)
        self.assertEqual((view["state"], view["status"]), ("failed", 400))
        self.assertIn("couldn't be rendered", view["message"])
        self.assertNotIn(tempfile.gettempdir(), view["message"])

    def test_the_time_limit_kills_blender_and_leaves_nothing(self):
        with tempfile.TemporaryDirectory() as work:
            body = {"format": "glb", "model": base64.b64encode(FIGHTER.read_bytes()).decode()}
            with self.assertRaises(Refused) as caught:
                render.render(body, timeout=2, work_root=work)
            self.assertEqual(caught.exception.status, 504)
            self.assertEqual(os.listdir(work), [])


if __name__ == "__main__":
    unittest.main()
