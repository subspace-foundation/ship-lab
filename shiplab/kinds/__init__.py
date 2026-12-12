# SPDX-License-Identifier: GPL-2.0-only
"""The job kinds. Each kind is one module in this package, so a new kind is a new file:

    KIND = "render"                    # the "kind" a POST /jobs body names

    def check(body: dict) -> None:     # optional: runs before the job is queued; raise Refused(400, ...)
        ...

    MAX_BODY = 28 * 1024 * 1024        # optional: the most bytes its request may have (default 3 MB);
                                       # above 3 MB, the request names its kind: POST /jobs?kind=...

    def startup() -> None:             # optional: runs once when the worker starts, before any job
        ...

    def run(body: dict, ctx) -> dict:  # runs on a worker thread; ctx is jobs.Context
        ...                            # the answer; "batch" and "ready" in it are reported beside it

A kind not here answers 501. The kinds the Dare ship service had, each added by its own change:
render (an uploaded 3D model), ship and front (PixelLab ships), graphic, turn and part (stock graphics),
and tripo (3D ships).
"""

import importlib
import pkgutil
import re
from collections.abc import Callable
from dataclasses import dataclass

from ..limits import MAX_BODY

PLANNED = ("render", "ship", "front", "graphic", "turn", "part", "tripo")
NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


@dataclass(frozen=True)
class Kind:
    name: str
    run: Callable
    check: Callable | None = None
    max_body: int = MAX_BODY
    startup: Callable | None = None


def load() -> dict[str, Kind]:
    """Every kind module in this package, by name."""
    kinds: dict[str, Kind] = {}
    for info in pkgutil.iter_modules(__path__):
        if info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{__name__}.{info.name}")
        name = getattr(module, "KIND", None)
        if not isinstance(name, str) or not NAME.match(name) or not callable(getattr(module, "run", None)):
            raise RuntimeError(f"shiplab.kinds.{info.name} needs a KIND name and a run function")
        if name in kinds:
            raise RuntimeError(f"two modules say they are the {name!r} kind")
        max_body = getattr(module, "MAX_BODY", MAX_BODY)
        if not isinstance(max_body, int) or max_body <= 0:
            raise RuntimeError(f"shiplab.kinds.{info.name}: MAX_BODY is a number of bytes")
        kinds[name] = Kind(name, module.run, getattr(module, "check", None), max_body, getattr(module, "startup", None))
    return kinds
