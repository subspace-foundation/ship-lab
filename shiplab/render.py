# SPDX-License-Identifier: GPL-2.0-only
"""A 3D model rendered into a ship sheet by the vendored ship kit (vendor/ship_kit) in Blender.

Containment, because the model comes from outside:
- the model is checked first: a .glb or .gltf may only carry its data inline (a `uri` naming a file could
  have Blender read anything on this machine), and an .obj loses its `mtllib` lines for the same reason;
- Blender runs with --factory-startup and --disable-autoexec (a model never runs scripts of its own),
  under `nice -n 10`, in a folder of its own that is removed afterwards, with scrubbed_env() (no keys) and
  a time limit (time_limit) after which its whole process group is killed;
- one render at a time. The systemd unit (deploy/) caps memory and tasks.

Blender is SHIPLAB_BLENDER, installed by deploy/install-blender.sh, which checks the pinned release's
SHA-256.
"""

import base64
import contextlib
import json
import logging
import os
import re
import shutil
import signal
import struct
import subprocess
import tempfile
import threading
from pathlib import Path

from .env import scrubbed_env
from .errors import Refused
from .paid import state_dir

log = logging.getLogger("shiplab.render")

SHIPKIT = Path(__file__).resolve().parent.parent / "vendor" / "ship_kit" / "shipkit.py"
BLENDER_ENV = "SHIPLAB_BLENDER"
# Time allowed: RENDER_SECONDS for one sheet (40 frames), and SECONDS_PER_SHEET more for each further sheet's
# worth of frames (a roll sheet is 10 sheets' worth; each team colour repeats it all). MAX_SHEETS caps one job.
RENDER_SECONDS = 180
SECONDS_PER_SHEET = 90  # a GitHub runner (4 vCPU) took 595 s for a roll sheet, 11 sheets' worth
MAX_SHEETS = 22
MAX_MODEL = 20 * 1024 * 1024
FORMATS = ("glb", "gltf", "obj")
SHEET_SIZE = (360, 144)  # 40 frames of 36 px, 10 x 4
ROLL_SIZE = (360, 1440)  # 10 roll angles x 40 frames
MAX_TINTS = 4
TINT_NAME = re.compile(r"^[a-z0-9_-]{1,16}$")
COLOUR = re.compile(r"^#[0-9a-fA-F]{6}$")
NOSES = ("auto", "+y", "-y", "+x", "-x")
UPS = ("auto", "+z", "-z", "+y", "-y", "+x", "-x")
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
OPTIONS = ("front", "nose", "up", "tilt", "camera", "palette", "outline", "tints", "roll")

_one = threading.Lock()


def work_dir(env=None) -> str:
    """The folder each render's own folder is made in: `render` in the state folder (SHIPLAB_STATE_DIR)."""
    return os.path.join(state_dir(os.environ if env is None else env), "render")


def sweep(root: str | None = None) -> int:
    """Removes the render folders a worker that was killed mid-render left behind; how many. Run at startup,
    before any render: only `render-*` folders go, anything else in the folder stays."""
    root = root or work_dir()
    try:
        names = os.listdir(root)
    except FileNotFoundError:
        return 0
    gone = 0
    for name in names:
        path = os.path.join(root, name)
        if name.startswith("render-") and os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
            gone += 1
    if gone:
        log.info("removed %d render folder(s) left by an earlier run", gone)
    return gone


def blender_path(env=None) -> str | None:
    """The Blender program, when SHIPLAB_BLENDER names one this worker can run."""
    path = (os.environ if env is None else env).get(BLENDER_ENV, "").strip()
    return path if path and os.path.isfile(path) and os.access(path, os.X_OK) else None


# --- the model ------------------------------------------------------------------------------------


def _uris(value) -> list[str]:
    """Every "uri" string anywhere in a glTF document."""
    found = []
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            for key, inner in item.items():
                if key == "uri":
                    found.append(inner if isinstance(inner, str) else "")
                else:
                    stack.append(inner)
        elif isinstance(item, list):
            stack.extend(item)
    return found


def _gltf_problem(doc) -> str | None:
    if not isinstance(doc, dict) or not isinstance(doc.get("asset"), dict):
        return "That isn't a glTF model."
    if any(not uri.startswith("data:") for uri in _uris(doc)):
        return "The model refers to other files. Send it as one .glb, or a .gltf with everything inside it."
    return None


def checked_model(fmt: str, data: bytes) -> bytes:
    """The model's bytes as they will be given to Blender; raises Refused (400) for one that can't be."""
    if fmt == "glb":
        if len(data) < 20 or data[:4] != b"glTF":
            raise Refused(400, "That isn't a .glb model.")
        version, length = struct.unpack("<II", data[4:12])
        chunk_len, chunk_type = struct.unpack("<II", data[12:20])
        if version != 2 or length != len(data) or chunk_type != 0x4E4F534A or 20 + chunk_len > len(data):
            raise Refused(400, "That .glb model can't be read.")
        try:
            doc = json.loads(data[20 : 20 + chunk_len])
        except ValueError:
            raise Refused(400, "That .glb model can't be read.") from None
        problem = _gltf_problem(doc)
        if problem:
            raise Refused(400, problem)
        return data
    if fmt == "gltf":
        try:
            doc = json.loads(data)
        except ValueError:
            raise Refused(400, "That .gltf model can't be read.") from None
        problem = _gltf_problem(doc)
        if problem:
            raise Refused(400, problem)
        return data
    if fmt == "obj":
        if b"\0" in data:
            raise Refused(400, "That isn't an .obj model.")
        text = data.decode("utf-8", "replace")
        lines = [line for line in text.splitlines() if not line.lstrip().lower().startswith("mtllib")]
        if not any(line.startswith("v ") for line in lines):
            raise Refused(400, "That .obj model has no vertices.")
        return ("\n".join(lines) + "\n").encode("utf-8")
    raise Refused(400, "Send a .glb, .gltf or .obj model.")


def model_from(body: dict) -> tuple[str, bytes]:
    """("glb" | "gltf" | "obj", the checked bytes) from a request's "format" and base64 "model"."""
    fmt = body.get("format")
    if fmt not in FORMATS:
        raise Refused(400, "Say the model's format: glb, gltf or obj.")
    raw = body.get("model")
    if not isinstance(raw, str) or not raw:
        raise Refused(400, "Send the model.")
    if len(raw) > (MAX_MODEL + 2) // 3 * 4:
        raise Refused(413, f"Models can be at most {MAX_MODEL // (1024 * 1024)} MB.")
    try:
        data = base64.b64decode(raw, validate=True)
    except ValueError:
        raise Refused(400, "The model isn't base64.") from None
    if len(data) > MAX_MODEL:
        raise Refused(413, f"Models can be at most {MAX_MODEL // (1024 * 1024)} MB.")
    return fmt, checked_model(fmt, data)


# --- options ----------------------------------------------------------------------------------------


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value


def kit_args(body: dict) -> tuple[list[str], list[str], bool]:
    """The ship kit's arguments for a request's options; also the tint names and whether a roll sheet
    is wanted. Raises Refused (400) for an option out of range."""
    unknown = set(body) - {"kind", "format", "model", *OPTIONS}
    if unknown:
        raise Refused(400, f"Unknown option: {sorted(unknown)[0]}.")
    args: list[str] = []
    front = body.get("front", 0)
    if not isinstance(front, int) or isinstance(front, bool) or not 0 <= front < 40:
        raise Refused(400, "The front is a frame from 0 to 39.")
    if front:
        args += ["--turn", str(front * 9)]  # frame n becomes frame 0: the ship turned n x 9 degrees more
    for name, allowed in (("nose", NOSES), ("up", UPS)):
        value = body.get(name, "auto")
        if value not in allowed:
            raise Refused(400, f"{name.title()} is one of {', '.join(allowed)}.")
        if value != "auto":
            args.append(f"--{name}={value}")
    tilt = body.get("tilt", 0)
    if not _number(tilt) or not 0 <= tilt <= 45:
        raise Refused(400, "Tilt is 0 to 45 degrees.")
    if tilt:
        args += ["--tilt", f"{float(tilt):g}"]
    camera = body.get("camera", "ortho")
    if camera not in ("ortho", "perspective"):
        raise Refused(400, "The camera is ortho or perspective.")
    if camera != "ortho":
        args += ["--camera", camera]
    palette = body.get("palette", 0)
    if not isinstance(palette, int) or isinstance(palette, bool) or not (palette == 0 or 2 <= palette <= 256):
        raise Refused(400, "The palette is 0 (off) or 2 to 256 colours.")
    if palette:
        args += ["--palette", str(palette)]
    outline = body.get("outline")
    if outline is not None:
        if not isinstance(outline, str) or not COLOUR.match(outline):
            raise Refused(400, "The outline is a colour like #101018.")
        args += ["--outline", outline]
    tints = body.get("tints", {})
    if not isinstance(tints, dict) or len(tints) > MAX_TINTS:
        raise Refused(400, f"Team colours are up to {MAX_TINTS} names, each with a colour.")
    for name, colour in tints.items():
        if name == "base" or not TINT_NAME.match(name) or not isinstance(colour, str) or not COLOUR.match(colour):
            raise Refused(400, "A team colour has a name (a-z, 0-9, - or _) and a colour like #e04040.")
        args += ["--tint", f"{name}={colour}"]
    roll = body.get("roll", False)
    if not isinstance(roll, bool):
        raise Refused(400, "Roll is true or false.")
    if roll:
        args.append("--roll-sheet")
    if sheets(list(tints), roll) > MAX_SHEETS:
        raise Refused(400, "That's too much for one render: with a roll sheet, pick at most one team colour.")
    return args, list(tints), roll


def sheets(tints: list[str], roll: bool) -> int:
    """How many sheets' worth of frames a render makes: 40 frames each."""
    return (1 + len(tints)) * (1 + 10 * roll)


def time_limit(tints: list[str], roll: bool) -> float:
    return RENDER_SECONDS + SECONDS_PER_SHEET * (sheets(tints, roll) - 1)


# --- Blender ----------------------------------------------------------------------------------------


def png_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 24 or not data.startswith(PNG_SIGNATURE) or data[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", data[16:24])


def _kit_message(stderr: bytes, workdir: str) -> str:
    """The kit's own error line (written for people), without this machine's paths."""
    for line in reversed(stderr.decode("utf-8", "replace").splitlines()):
        if line.startswith("[ship-kit] error: "):
            text = line[len("[ship-kit] error: ") :].replace(workdir + os.sep, "").replace(workdir, "")
            return text.strip()[:200]
    return ""


def _read(path: str, size: tuple[int, int], what: str) -> bytes:
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        raise Refused(500, f"Blender wrote no {what}.") from None
    if png_size(data) != size:
        raise Refused(500, f"Blender's {what} isn't {size[0]}x{size[1]}.")
    return data


def render(body: dict, blender: str | None = None, timeout: float | None = None, work_root: str | None = None):
    """The sheets for a render request: {"sheet", "roll"?, "tints"?: {name: {"sheet", "roll"?}}}, as PNG bytes.
    Raises Refused."""
    fmt, model = model_from(body)
    args, tints, roll = kit_args(body)
    if timeout is None:
        timeout = time_limit(tints, roll)
    exe = blender or blender_path()
    if exe is None:
        raise Refused(503, "Rendering 3D models is not set up on this server.")
    with _one:
        work_root = work_root or work_dir()
        os.makedirs(work_root, mode=0o700, exist_ok=True)
        workdir = tempfile.mkdtemp(prefix="render-", dir=work_root)
        try:
            model_path = os.path.join(workdir, f"model.{fmt}")
            with open(model_path, "wb") as f:
                f.write(model)
            out = os.path.join(workdir, "ship.png")
            cmd = [exe, "-b", "--factory-startup", "--disable-autoexec", "--python", str(SHIPKIT), "--",
                   "--model", model_path, "--out", out, "--no-gif", *args]  # fmt: skip
            if shutil.which("nice"):
                cmd = ["nice", "-n", "10", *cmd]
            env = scrubbed_env()
            env.update(HOME=workdir, TMPDIR=workdir)  # Blender's settings and the kit's renders stay in here
            proc = subprocess.Popen(  # noqa: S603 (a fixed program and arguments, no shell)
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                cwd=workdir, env=env, start_new_session=True,
            )  # fmt: skip
            try:
                _, stderr = proc.communicate(timeout=timeout)
            except BaseException as exc:
                # Out of time, or anything else while waiting (even an interrupt): Blender and all it
                # started go, and are reaped, before the folder is removed.
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate()
                if isinstance(exc, subprocess.TimeoutExpired):
                    raise Refused(504, f"Rendering took longer than {int(timeout)} s. Try a simpler model.") from None
                raise
            if proc.returncode != 0:
                message = _kit_message(stderr, workdir)
                log.warning("render failed (exit %s): %s", proc.returncode, message or "no message")
                raise Refused(400, f"That model couldn't be rendered{': ' + message if message else '.'}")
            result: dict = {"sheet": _read(out, SHEET_SIZE, "sheet")}
            if roll:
                result["roll"] = _read(os.path.join(workdir, "ship-roll.png"), ROLL_SIZE, "roll sheet")
            if tints:
                result["tints"] = {}
                for name in tints:
                    sheets = {"sheet": _read(os.path.join(workdir, f"ship-{name}.png"), SHEET_SIZE, "sheet")}
                    if roll:
                        sheets["roll"] = _read(os.path.join(workdir, f"ship-{name}-roll.png"), ROLL_SIZE, "roll sheet")
                    result["tints"][name] = sheets
            return result
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
