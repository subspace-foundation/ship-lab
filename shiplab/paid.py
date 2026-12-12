# SPDX-License-Identifier: GPL-2.0-only
"""The paid path: every call to a paid provider goes through Gate.call.

- **Off unless set up.** A provider's calls are refused (503) unless its key, SHIPLAB_DAILY_CAP_USD and
  SHIPLAB_MONTHLY_CAP_USD are all set.
- **Ledger first.** One JSON line (provider, endpoint, estimated USD, job id, UTC time) is appended to the
  ledger and fsynced *before* the call. If it can't be written, no call is made (503). A row is never
  removed, so a call that fails still counts.
- **Caps.** The estimated spend today and this month (UTC), the ledger's rows plus this call, must stay
  within the caps. Tripo also has its own daily count, SHIPLAB_TRIPO_DAILY_CAP (default 5).
- **Pacing.** One paid call at a time, and GAP_SECONDS between the end of one and the start of the next.
  A call that would break either is refused (429) rather than queued.

Paid generation is for the zone's admins: the site service decides who may ask. This module is the
worker's own backstop, so a mistake upstream can't spend past the caps.
"""

import contextlib
import datetime
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterator, Mapping

from .errors import Refused

log = logging.getLogger("shiplab.paid")

KEY_ENV = {"pixellab": "SHIPLAB_PIXELLAB_KEY", "tripo": "SHIPLAB_TRIPO_KEY"}
DAILY_CAP_ENV = "SHIPLAB_DAILY_CAP_USD"
MONTHLY_CAP_ENV = "SHIPLAB_MONTHLY_CAP_USD"
TRIPO_CAP_ENV = "SHIPLAB_TRIPO_DAILY_CAP"
TRIPO_CAP_DEFAULT = 5
STATE_ENV = "SHIPLAB_STATE_DIR"
LEDGER_NAME = "paid-ledger.jsonl"
GAP_SECONDS = 15.0

# Estimated USD per call, by (provider, endpoint). Every paid endpoint must be listed: an unlisted one is
# refused, not guessed. The estimates are on the high side until a live check sets them.
COSTS: dict[tuple[str, str], float] = {
    ("pixellab", "create-image-pixflux"): 0.05,
    ("pixellab", "generate-with-style-v2"): 0.05,
    ("pixellab", "edit-image"): 0.05,
    ("tripo", "text-to-model"): 0.20,
}


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def _positive_number(raw: str | None) -> float | None:
    try:
        value = float((raw or "").strip())
    except ValueError:
        return None
    return value if value > 0 and value == value and value != float("inf") else None


def state_dir(env: Mapping[str, str]) -> str:
    """Where the ledger lives: SHIPLAB_STATE_DIR, else systemd's STATE_DIRECTORY, else ./state."""
    folder = env.get(STATE_ENV, "").strip() or env.get("STATE_DIRECTORY", "").split(":")[0].strip()
    return folder or os.path.join(os.getcwd(), "state")


class Gate:
    """Decides whether a paid call may be made, and records it first. One per process."""

    def __init__(
        self,
        env: Mapping[str, str] | None = None,
        ledger_path: str | None = None,
        now: Callable[[], datetime.datetime] = _utcnow,
        clock: Callable[[], float] = time.monotonic,
        gap: float = GAP_SECONDS,
    ):
        self._env = os.environ if env is None else env
        self.ledger_path = ledger_path or os.path.join(state_dir(self._env), LEDGER_NAME)
        self._now = now
        self._clock = clock
        self._gap = gap
        self._busy = threading.Lock()
        self._next = float("-inf")  # the clock time the next paid call may start

    # --- what is set up ---------------------------------------------------------------------------

    def _key(self, provider: str) -> str:
        name = KEY_ENV.get(provider)
        return self._env.get(name, "").strip() if name else ""

    def caps(self) -> tuple[float | None, float | None]:
        """(daily, monthly) caps in USD; None where one isn't set to a positive number."""
        return _positive_number(self._env.get(DAILY_CAP_ENV)), _positive_number(self._env.get(MONTHLY_CAP_ENV))

    def tripo_cap(self) -> int:
        raw = self._env.get(TRIPO_CAP_ENV, "").strip()
        try:
            cap = int(raw) if raw else TRIPO_CAP_DEFAULT
        except ValueError:
            cap = TRIPO_CAP_DEFAULT
        return max(0, cap)

    def ready(self, provider: str) -> bool:
        """Whether calls to `provider` can be made at all: its key and both caps are set."""
        daily, monthly = self.caps()
        return bool(self._key(provider)) and daily is not None and monthly is not None

    # --- the ledger -------------------------------------------------------------------------------

    def _rows(self) -> list[dict]:
        try:
            with open(self.ledger_path, encoding="utf-8") as f:
                lines = f.read().splitlines()
        except FileNotFoundError:
            return []
        except OSError as exc:
            log.error("paid ledger unreadable: %s", type(exc).__name__)
            raise Refused(503, "Paid drawing is paused: its ledger can't be read.") from exc
        rows = []
        for line in lines:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError
                rows.append(row)
            except ValueError:
                # Unreadable (a torn write, say): counted at the highest cost, today, so it can't hide spend.
                rows.append({"provider": "?", "usd": max(COSTS.values()), "at": None})
        return rows

    def spent(self) -> dict:
        """What the ledger holds for today and this month (UTC): {"today", "month": USD, "tripo_today": n}."""
        now = self._now()
        day, month = now.strftime("%Y-%m-%d"), now.strftime("%Y-%m")
        today = this_month = 0.0
        tripo = 0
        for row in self._rows():
            at = row.get("at") if isinstance(row.get("at"), str) else None
            usd = row.get("usd")
            usd = float(usd) if isinstance(usd, (int, float)) and not isinstance(usd, bool) else max(COSTS.values())
            if at is None or at.startswith(day):
                today += usd
                tripo += row.get("provider") == "tripo"
            if at is None or at.startswith(month):
                this_month += usd
        return {"today": today, "month": this_month, "tripo_today": tripo}

    def _append(self, row: dict) -> None:
        folder = os.path.dirname(self.ledger_path) or "."
        os.makedirs(folder, exist_ok=True)
        new = not os.path.exists(self.ledger_path)
        line = json.dumps(row, separators=(",", ":")) + "\n"
        fd = os.open(self.ledger_path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            # A row torn by a crash has no newline: end it first, so this row stays a line of its own.
            if os.fstat(fd).st_size > 0 and os.pread(fd, 1, os.fstat(fd).st_size - 1) != b"\n":
                line = "\n" + line
            view = memoryview(line.encode("utf-8"))
            while view:
                view = view[os.write(fd, view) :]
            os.fsync(fd)
        finally:
            os.close(fd)
        if new:  # the file's name, too, must survive a crash
            with contextlib.suppress(OSError):
                dfd = os.open(folder, os.O_RDONLY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)

    # --- a paid call ------------------------------------------------------------------------------

    @contextlib.contextmanager
    def call(self, provider: str, endpoint: str, job_id: str) -> Iterator[str]:
        """Use as `with gate.call("pixellab", "create-image-pixflux", ctx.job_id) as key:` around the one
        request to the provider. Refuses (raises Refused) before the request when it may not be made;
        yields the provider's key once the ledger row is on disk."""
        cost = COSTS.get((provider, endpoint))
        if cost is None:
            raise Refused(500, "That drawing has no price set, so it can't be paid for.")
        key = self._key(provider)
        daily, monthly = self.caps()
        if not key or daily is None or monthly is None:
            raise Refused(503, "Paid drawing is not set up on this server.")
        if not self._busy.acquire(blocking=False):
            raise Refused(429, "Another paid drawing is being made. Try again in a few seconds.")
        try:
            wait = self._next - self._clock()
            if wait > 0:
                raise Refused(429, f"The painter is cooling down. Try again in {int(wait) + 1} s.")
            spent = self.spent()
            if provider == "tripo" and spent["tripo_today"] >= self.tripo_cap():
                raise Refused(429, "Today's 3D models are used up. Try again tomorrow (UTC).")
            if spent["today"] + cost > daily + 1e-9:
                raise Refused(429, "Today's paid drawing budget is used up. Try again tomorrow (UTC).")
            if spent["month"] + cost > monthly + 1e-9:
                raise Refused(429, "This month's paid drawing budget is used up.")
            row = {
                "provider": provider,
                "endpoint": endpoint,
                "usd": cost,
                "job": job_id,
                "at": self._now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
            try:
                self._append(row)
            except OSError as exc:
                log.error("paid ledger unwritable (%s): no call made", type(exc).__name__)
                raise Refused(503, "Paid drawing is paused: its ledger can't be written.") from exc
            log.info("paid call %s %s for job %s (est. $%.2f)", provider, endpoint, job_id, cost)
            try:
                yield key
            finally:
                self._next = self._clock() + self._gap
        finally:
            self._busy.release()
