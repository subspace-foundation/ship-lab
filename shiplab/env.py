# SPDX-License-Identifier: GPL-2.0-only
"""The worker's environment, and the scrubbed one its child processes get."""

import os
import re
from collections.abc import Mapping

# Provider keys live only in this process's environment. A child process (Blender, for one) gets none of
# them, nor anything else named like a secret.
_SECRET = re.compile(r"^SHIPLAB_.*KEY$|(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?)$", re.IGNORECASE)


def scrubbed_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """A copy of `env` (default: this process's) for a child process: every SHIPLAB_*KEY dropped, and every
    other variable whose name ends in KEY, TOKEN, SECRET, PASSWORD or CREDENTIALS."""
    source = os.environ if env is None else env
    return {name: value for name, value in source.items() if not _SECRET.search(name)}
