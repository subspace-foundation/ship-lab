# SPDX-License-Identifier: GPL-2.0-only
"""`render`: a ship sheet (and roll sheet, and team colours) from an uploaded 3D model. Free: no paid call.

    {"kind": "render", "format": "glb" | "gltf" | "obj", "model": <base64, at most 20 MB>,
     "front": 0-39, "nose": "auto" | "+y" | ..., "up": "auto" | "+z" | ..., "tilt": 0-45,
     "camera": "ortho" | "perspective", "palette": 0 | 2-256, "outline": "#rrggbb",
     "tints": {"red": "#e04040", ...}, "roll": true}
    -> {"sheet": <base64 PNG 360x144>, "roll"?: <base64 PNG 360x1440>,
        "tints"?: {"red": {"sheet", "roll"?}}}

Rendering a model again (other options, or after a failure) is just another render job: the site keeps
the model, and nothing is paid for.
"""

import base64

from .. import render

KIND = "render"
MAX_BODY = (render.MAX_MODEL + 2) // 3 * 4 + 64 * 1024  # the model as base64, and the options


def startup() -> None:
    render.sweep()


def check(body: dict) -> None:
    render.model_from(body)
    render.kit_args(body)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def run(body: dict, ctx) -> dict:
    sheets = render.render(body)
    out: dict = {"sheet": _b64(sheets["sheet"])}
    if "roll" in sheets:
        out["roll"] = _b64(sheets["roll"])
    if "tints" in sheets:
        out["tints"] = {name: {k: _b64(v) for k, v in s.items()} for name, s in sheets["tints"].items()}
    return out
