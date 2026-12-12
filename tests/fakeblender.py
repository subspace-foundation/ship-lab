# SPDX-License-Identifier: GPL-2.0-only
"""A stand-in for Blender running the ship kit, for tests on machines without Blender.

make(folder) writes an executable that reads its arguments as `blender ... -- --model M --out O [...]`
and, by FAKE_BLENDER_MODE: "ok" writes the sheets the kit would (sizes from the arguments), "fail" prints
a kit error naming the model's path and exits 2, "sleep" hangs, "small" writes a sheet of the wrong size.
FAKE_BLENDER_REPORT, when set, gets {argv, env, cwd} as JSON.
"""

import os
import stat
import sys

SCRIPT = r"""
import json, os, struct, sys, time, zlib

def png(w, h):
    raw = b"".join(b"\0" + b"\0\0\0\0" * w for _ in range(h))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")

argv = sys.argv[1:]
kit = argv[argv.index("--") + 1:]
report = os.environ.get("FAKE_BLENDER_REPORT")
if report:
    with open(report, "w") as f:
        json.dump({"argv": argv, "env": dict(os.environ), "cwd": os.getcwd()}, f)
mode = os.environ.get("FAKE_BLENDER_MODE", "ok")
model, out = kit[kit.index("--model") + 1], kit[kit.index("--out") + 1]
if mode == "fail":
    print("[ship-kit] error: " + model + ": no meshes in the file", file=sys.stderr)
    sys.exit(2)
if mode == "sleep":
    time.sleep(60)
w, h = (100, 40) if mode == "small" else (360, 144)
stem = out[:-4]
names = [""] + ["-" + kit[i + 1].split("=")[0] for i, a in enumerate(kit) if a == "--tint"]
for name in names:
    with open(stem + name + ".png", "wb") as f:
        f.write(png(w, h))
    if "--roll-sheet" in kit:
        with open(stem + name + "-roll.png", "wb") as f:
            f.write(png(360, 1440))
"""


def make(folder: str) -> str:
    path = os.path.join(folder, "blender")
    with open(path, "w") as f:
        f.write(f"#!{sys.executable}\n{SCRIPT}")
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
    return path
