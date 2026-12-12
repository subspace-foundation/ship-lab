# SPDX-License-Identifier: GPL-2.0-only
"""The one error a job kind raises on purpose."""


class Refused(Exception):
    """A request the worker won't carry out. `message` is written for the person asking.

    `status` is the HTTP status it answers with (for POST /jobs) or reports (in a failed job).
    `batch`, when set, can be sent again for free and may work (a model still being made, say).
    """

    def __init__(self, status: int, message: str, batch: str | None = None):
        super().__init__(message)
        self.status = status
        self.batch = batch
