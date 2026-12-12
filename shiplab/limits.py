# SPDX-License-Identifier: GPL-2.0-only
"""Limits every request and result shares (from the Dare ship service this worker is ported from)."""

MAX_BODY = 3 * 1024 * 1024  # a sheet, a reference and an uploaded picture, as base64
MAX_PROMPT = 500  # characters in a description
RESULT_TTL = 30 * 60  # seconds a finished job's result is kept
MAX_JOBS = 256  # jobs kept at once, finished ones included
WORKERS = 4  # jobs run at once (paid calls are still one at a time: paid.py)


def prompt_problem(value) -> str | None:
    """Why a description can't be used, or None. A missing description is for each kind to judge."""
    if value is None:
        return None
    if not isinstance(value, str):
        return "Write the description as text."
    if len(value.strip()) > MAX_PROMPT:
        return f"Keep the description under {MAX_PROMPT + 1} characters."
    if any(ord(ch) < 32 and ch not in "\t\n" for ch in value) or "\x7f" in value:
        return "Use plain text in the description."
    return None
