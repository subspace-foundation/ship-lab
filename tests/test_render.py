# SPDX-License-Identifier: GPL-2.0-only
import base64
import hashlib
import json
import os
import re
import struct
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from shiplab import kinds, render
from shiplab.errors import Refused
from shiplab.jobs import Jobs
from shiplab.paid import Gate
from tests import fakeblender

ROOT = Path(__file__).resolve().parent.parent
KIT = ROOT / "vendor" / "ship_kit"


def glb(doc: dict, binary: bytes = b"") -> bytes:
    js = json.dumps(doc).encode()
    js += b" " * (-len(js) % 4)
    body = struct.pack("<II", len(js), 0x4E4F534A) + js
    if binary:
        binary += b"\0" * (-len(binary) % 4)
        body += struct.pack("<II", len(binary), 0x004E4942) + binary
    return b"glTF" + struct.pack("<II", 2, 12 + len(body)) + body


GOOD_DOC = {"asset": {"version": "2.0"}, "buffers": [{"byteLength": 4}], "meshes": []}


def request(model: bytes = None, fmt: str = "glb", **options) -> dict:
    model = glb(GOOD_DOC, b"abcd") if model is None else model
    return {"kind": "render", "format": fmt, "model": base64.b64encode(model).decode(), **options}


class VendoredKitTest(unittest.TestCase):
    def test_the_files_are_the_upstream_ones(self):
        table = dict(re.findall(r"^\| `([^`]+)` \| `([0-9a-f]{64})` \|$", (KIT / "SOURCE.md").read_text(), re.M))
        self.assertEqual(set(table), {"shipkit.py", "shipsheet.py", "examples/test-fighter.glb"})
        for name, digest in table.items():
            with self.subTest(name=name):
                self.assertEqual(hashlib.sha256((KIT / name).read_bytes()).hexdigest(), digest)

    def test_the_render_kind_is_loaded(self):
        kind = kinds.load()["render"]
        self.assertGreater(kind.max_body, 20 * 1024 * 1024 * 4 // 3)


class ModelTest(unittest.TestCase):
    def refused(self, body, status=400):
        with self.assertRaises(Refused) as caught:
            render.model_from(body)
        self.assertEqual(caught.exception.status, status, caught.exception)
        return str(caught.exception)

    def test_a_glb_with_its_data_inside(self):
        doc = {**GOOD_DOC, "images": [{"uri": "data:image/png;base64,AAAA"}]}
        fmt, data = render.model_from(request(glb(doc)))
        self.assertEqual((fmt, data), ("glb", glb(doc)))

    def test_any_file_reference_is_refused(self):
        for doc in [
            {**GOOD_DOC, "buffers": [{"uri": "model.bin", "byteLength": 4}]},
            {**GOOD_DOC, "images": [{"uri": "/etc/passwd"}]},
            {**GOOD_DOC, "extensions": {"X_thing": {"deep": [{"uri": "../../secret"}]}}},
            {**GOOD_DOC, "images": [{"uri": 5}]},
        ]:
            with self.subTest(doc=doc):
                self.assertIn("other files", self.refused(request(glb(doc))))
                self.assertIn("other files", self.refused(request(json.dumps(doc).encode(), "gltf")))

    def test_broken_glb(self):
        good = glb(GOOD_DOC)
        for data in [b"", b"glTF", good[:-1], b"GLTF" + good[4:], good[:4] + struct.pack("<I", 1) + good[8:]]:
            with self.subTest(data=data[:12]):
                self.refused(request(data))
        self.refused(request(glb({"no": "asset"})))

    def test_obj_loses_its_material_library(self):
        obj = b"mtllib /etc/shadow\nv 0 0 0\nv 1 0 0\nv 0 1 0\n  MTLLIB x.mtl\nf 1 2 3\n"
        fmt, data = render.model_from(request(obj, "obj"))
        self.assertEqual(data, b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
        self.refused(request(b"f 1 2 3\n", "obj"))
        self.refused(request(b"v 0 0 0\0", "obj"))

    def test_format_and_encoding(self):
        self.refused({"model": "AAAA"})
        self.refused({"format": "fbx", "model": "AAAA"})
        self.refused({"format": "blend", "model": "AAAA"})
        self.refused({"format": "glb"})
        self.refused({"format": "glb", "model": "not base64!"})

    def test_too_big(self):
        self.assertIn("20 MB", self.refused({"format": "glb", "model": "A" * (render.MAX_MODEL * 4 // 3 + 8)}, 413))
        with mock.patch.object(render, "MAX_MODEL", 10):
            self.refused(request(glb(GOOD_DOC)), 413)


class OptionsTest(unittest.TestCase):
    def test_defaults_add_nothing(self):
        self.assertEqual(render.kit_args(request()), ([], [], False))

    def test_every_option(self):
        args, tints, roll = render.kit_args(request(
            front=10, nose="-y", up="+y", tilt=25, camera="perspective", palette=32, outline="#101018",
            tints={"red": "#e04040"}, roll=True,
        ))  # fmt: skip
        self.assertEqual(args, ["--turn", "90", "--nose=-y", "--up=+y", "--tilt", "25", "--camera", "perspective",
                                "--palette", "32", "--outline", "#101018", "--tint", "red=#e04040",
                                "--roll-sheet"])  # fmt: skip
        self.assertEqual((tints, roll), (["red"], True))

    def test_the_time_limit_grows_with_the_frames(self):
        self.assertEqual(render.time_limit([], False), 180)
        self.assertEqual(render.time_limit(["red"], False), 270)
        self.assertEqual(render.time_limit([], True), 1080)
        self.assertEqual(render.time_limit(["red"], True), 180 + 90 * 21)
        render.kit_args(request(roll=True, tints={"red": "#e04040"}))
        render.kit_args(request(tints={f"t{i}": "#e04040" for i in range(4)}))
        with self.assertRaises(Refused):
            render.kit_args(request(roll=True, tints={"red": "#e04040", "blue": "#4070ff"}))

    def test_bad_options(self):
        for options in [
            {"front": 40}, {"front": -1}, {"front": 1.5}, {"front": True},
            {"nose": "+z"}, {"up": "sideways"}, {"tilt": 46}, {"tilt": -1}, {"tilt": "5"},
            {"camera": "fisheye"}, {"palette": 1}, {"palette": 257}, {"palette": True},
            {"outline": "red"}, {"outline": "#12345"},
            {"tints": {"Red": "#e04040"}}, {"tints": {"red": "e04040"}}, {"tints": {"base": "#e04040"}},
            {"tints": {f"t{i}": "#e04040" for i in range(5)}}, {"tints": ["red"]},
            {"roll": "yes"}, {"frame": 64}, {"pack": "x"},
        ]:  # fmt: skip
            with self.subTest(options=options), self.assertRaises(Refused) as caught:
                render.kit_args(request(**options))
            self.assertEqual(caught.exception.status, 400)


class FakeBlenderTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.blender = fakeblender.make(self.dir.name)
        self.work = os.path.join(self.dir.name, "work")
        os.mkdir(self.work)
        self.report = os.path.join(self.dir.name, "report.json")

    def run_render(self, body, mode="ok", timeout=None, **env):
        environment = {"FAKE_BLENDER_MODE": mode, "FAKE_BLENDER_REPORT": self.report, **env}
        with mock.patch.dict(os.environ, environment):
            return render.render(body, blender=self.blender, timeout=timeout, work_root=self.work)

    def reported(self):
        with open(self.report) as f:
            return json.load(f)

    def test_a_render(self):
        sheets = self.run_render(request(front=3), SHIPLAB_PIXELLAB_KEY="secret-1", SHIPLAB_TRIPO_KEY="secret-2")
        self.assertEqual(render.png_size(sheets["sheet"]), (360, 144))
        self.assertEqual(set(sheets), {"sheet"})
        seen = self.reported()
        argv = seen["argv"]
        self.assertEqual(argv[:5], ["-b", "--factory-startup", "--disable-autoexec", "--python",
                                    str(render.SHIPKIT)])  # fmt: skip
        kit = argv[argv.index("--") + 1 :]
        self.assertEqual(kit[0], "--model")
        self.assertTrue(kit[1].endswith("model.glb"))
        self.assertEqual(kit[4:], ["--no-gif", "--turn", "27"])
        self.assertNotIn("SHIPLAB_PIXELLAB_KEY", seen["env"])
        self.assertNotIn("SHIPLAB_TRIPO_KEY", seen["env"])
        self.assertEqual(os.path.realpath(seen["env"]["HOME"]), os.path.realpath(seen["cwd"]))
        self.assertEqual(os.path.realpath(os.path.dirname(seen["cwd"])), os.path.realpath(self.work))
        self.assertEqual(os.listdir(self.work), [], "nothing is left behind")

    def test_roll_and_team_colours(self):
        sheets = self.run_render(request(roll=True, tints={"red": "#e04040"}))
        self.assertEqual(render.png_size(sheets["roll"]), (360, 1440))
        self.assertEqual(set(sheets["tints"]), {"red"})
        four = self.run_render(request(tints={f"t{i}": "#e04040" for i in range(4)}))
        self.assertEqual(set(four["tints"]), {"t0", "t1", "t2", "t3"})
        self.assertNotIn("roll", four["tints"]["t0"])
        for tint in sheets["tints"].values():
            self.assertEqual(render.png_size(tint["sheet"]), (360, 144))
            self.assertEqual(render.png_size(tint["roll"]), (360, 1440))
        self.assertEqual(os.listdir(self.work), [])

    def test_a_model_blender_cant_render(self):
        with self.assertLogs("shiplab.render", "WARNING"), self.assertRaises(Refused) as caught:
            self.run_render(request(), "fail")
        self.assertEqual(caught.exception.status, 400)
        self.assertEqual(str(caught.exception), "That model couldn't be rendered: model.glb: no meshes in the file")
        self.assertEqual(os.listdir(self.work), [])

    def test_a_render_that_takes_too_long_is_killed(self):
        started = time.monotonic()
        with self.assertRaises(Refused) as caught:
            self.run_render(request(), "sleep", timeout=0.5)
        self.assertEqual(caught.exception.status, 504)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(os.listdir(self.work), [])

    def test_blender_is_killed_whatever_stops_the_wait(self):
        real = subprocess.Popen.communicate
        seen = {}

        def interrupted(proc, *args, timeout=None, **kw):
            if timeout is not None:
                seen["proc"] = proc
                raise KeyboardInterrupt
            return real(proc, *args, **kw)

        with mock.patch.object(subprocess.Popen, "communicate", interrupted), self.assertRaises(KeyboardInterrupt):
            self.run_render(request(), "sleep", timeout=30)
        self.assertIsNotNone(seen["proc"].returncode, "Blender was killed and reaped")
        self.assertEqual(os.listdir(self.work), [])

    def test_the_render_folder_is_in_the_state_folder(self):
        state = os.path.join(self.dir.name, "state")
        self.assertEqual(render.work_dir({"SHIPLAB_STATE_DIR": state}), os.path.join(state, "render"))
        with mock.patch.dict(os.environ, {"SHIPLAB_STATE_DIR": state, "FAKE_BLENDER_MODE": "ok"}):
            render.render(request(), blender=self.blender)
        self.assertEqual(os.listdir(os.path.join(state, "render")), [])
        self.assertEqual(os.stat(os.path.join(state, "render")).st_mode & 0o777, 0o700)

    def test_startup_sweeps_what_a_killed_worker_left(self):
        for name in ("render-abc", "render-def"):
            os.makedirs(os.path.join(self.work, name, "out"))
        os.mkdir(os.path.join(self.work, "keep-me"))
        with open(os.path.join(self.work, "render-file"), "w"):
            pass
        os.symlink(self.dir.name, os.path.join(self.work, "render-link"))
        with self.assertLogs("shiplab.render", "INFO"):
            self.assertEqual(render.sweep(self.work), 2)
        self.assertEqual(sorted(os.listdir(self.work)), ["keep-me", "render-file", "render-link"])
        self.assertEqual(render.sweep(os.path.join(self.dir.name, "none")), 0)

    def test_the_worker_sweeps_at_startup(self):
        os.makedirs(os.path.join(self.dir.name, "state", "render", "render-old"))
        jobs = Jobs(kinds.load(), Gate(env={}), submit=lambda fn, *a: None)
        with mock.patch.dict(os.environ, {"SHIPLAB_STATE_DIR": os.path.join(self.dir.name, "state")}):
            with self.assertLogs("shiplab.render", "INFO"):
                jobs.startup()
        self.assertEqual(os.listdir(os.path.join(self.dir.name, "state", "render")), [])

    def test_a_sheet_of_the_wrong_size(self):
        with self.assertRaises(Refused) as caught:
            self.run_render(request(), "small")
        self.assertEqual(caught.exception.status, 500)
        self.assertEqual(os.listdir(self.work), [])

    def test_a_bad_request_never_starts_blender(self):
        with self.assertRaises(Refused):
            self.run_render(request(glb({"asset": {}, "buffers": [{"uri": "x.bin"}]})))
        self.assertFalse(os.path.exists(self.report))

    def test_without_blender(self):
        with mock.patch.dict(os.environ, {"SHIPLAB_BLENDER": ""}), self.assertRaises(Refused) as caught:
            render.render(request())
        self.assertEqual(caught.exception.status, 503)

    def test_through_the_job_api(self):
        jobs = Jobs(kinds.load(), Gate(env={}), submit=lambda fn, *a: fn(*a))
        env = {"SHIPLAB_BLENDER": self.blender, "FAKE_BLENDER_MODE": "ok"}
        with mock.patch.dict(os.environ, env):
            view = jobs.get(jobs.start(request(roll=True), size=5_000_000))
        self.assertEqual(view["state"], "done", view)
        self.assertEqual(render.png_size(base64.b64decode(view["result"]["sheet"])), (360, 144))
        self.assertEqual(render.png_size(base64.b64decode(view["result"]["roll"])), (360, 1440))

    def test_a_large_body_is_only_for_kinds_that_take_one(self):
        jobs = Jobs(kinds.load(), Gate(env={}), submit=lambda fn, *a: None)
        self.assertEqual(jobs.max_body("render"), kinds.load()["render"].max_body)
        self.assertEqual(jobs.max_body(), 3 * 1024 * 1024, "a request that names no kind")
        self.assertEqual(jobs.max_body("nothing"), 3 * 1024 * 1024)
        from shiplab.kinds import Kind

        jobs.kinds["small"] = Kind("small", lambda b, c: {})
        with self.assertRaises(Refused) as caught:
            jobs.start({"kind": "small"}, size=4 * 1024 * 1024)
        self.assertEqual(caught.exception.status, 413)
        with self.assertRaises(Refused) as caught:
            jobs.start(request(), size=jobs.max_body("render") + 1)
        self.assertEqual(caught.exception.status, 413)
