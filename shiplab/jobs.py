# SPDX-License-Identifier: GPL-2.0-only
"""Jobs: a request is queued, run on a worker thread, and its answer kept for RESULT_TTL.

    queued -> running -> done (result) | failed (message, status)

A finished job is forgotten RESULT_TTL seconds after it finished; one still queued or running is kept.
"""

import logging
import secrets
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import limits
from .errors import Refused
from .kinds import NAME, Kind
from .paid import Gate
from .providers import ProviderError

log = logging.getLogger("shiplab.jobs")


@dataclass
class Context:
    """What a kind's run function gets beside the request: its job's id (for the paid ledger) and the gate."""

    job_id: str
    gate: Gate


@dataclass
class Job:
    id: str
    kind: str
    body: dict
    state: str = "queued"
    result: dict | None = None
    message: str | None = None
    status: int | None = None
    batch: str | None = None
    ready: bool | None = None
    finished: float | None = None
    created: float = field(default=0.0)

    def view(self) -> dict:
        out: dict = {"id": self.id, "kind": self.kind, "state": self.state}
        if self.state == "done":
            out["result"] = self.result
        if self.state == "failed":
            out["message"] = self.message
            out["status"] = self.status
        if self.batch is not None:
            out["batch"] = self.batch
        if self.ready is not None:
            out["ready"] = self.ready
        return out


class Jobs:
    """The job store and its worker threads."""

    def __init__(
        self,
        kinds: dict[str, Kind],
        gate: Gate,
        clock: Callable[[], float] = time.monotonic,
        ttl: float = limits.RESULT_TTL,
        max_jobs: int = limits.MAX_JOBS,
        workers: int = limits.WORKERS,
        submit: Callable | None = None,
    ):
        self.kinds = kinds
        self.gate = gate
        self._clock = clock
        self._ttl = ttl
        self._max = max_jobs
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._pool = None
        if submit is None:
            self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="shiplab-job")
            submit = self._pool.submit
        self._submit = submit  # tests may run jobs by hand

    def _sweep(self) -> None:
        now = self._clock()
        for job_id in [j.id for j in self._jobs.values() if j.finished is not None and now - j.finished >= self._ttl]:
            del self._jobs[job_id]

    def max_body(self, kind_name: str | None = None) -> int:
        """The most bytes a request may have before its body is read: the named kind's limit, else 3 MB."""
        kind = self.kinds.get(kind_name) if kind_name else None
        return kind.max_body if kind is not None else limits.MAX_BODY

    def startup(self) -> None:
        """Each kind's startup step, once, before the worker takes requests."""
        for kind in self.kinds.values():
            if kind.startup is not None:
                kind.startup()

    def start(self, body: dict, size: int | None = None) -> str:
        """Queue a job for `body` (`size` bytes long, when known); its id. Raises Refused for a request that
        can't be queued."""
        kind_name = body.get("kind")
        if not isinstance(kind_name, str) or not NAME.match(kind_name):
            raise Refused(400, "Say which kind of job this is.")
        kind = self.kinds.get(kind_name)
        if kind is None:
            raise Refused(501, f"This worker doesn't make {kind_name!r} jobs.")
        if size is not None and size > kind.max_body:
            raise Refused(413, "Request too large.")
        problem = limits.prompt_problem(body.get("prompt"))
        if problem:
            raise Refused(400, problem)
        if kind.check is not None:
            kind.check(body)
        with self._lock:
            self._sweep()
            if len(self._jobs) >= self._max:
                oldest = min(
                    (j for j in self._jobs.values() if j.finished is not None), key=lambda j: j.finished, default=None
                )
                if oldest is None:
                    raise Refused(503, "The worker is busy. Try again in a minute.")
                del self._jobs[oldest.id]
            job = Job(id=secrets.token_urlsafe(16), kind=kind_name, body=body, created=self._clock())
            self._jobs[job.id] = job
        self._submit(self._run, job, kind)
        return job.id

    def get(self, job_id: str) -> dict | None:
        """The job's state as GET /jobs/{id} reports it; None when unknown or expired."""
        with self._lock:
            self._sweep()
            job = self._jobs.get(job_id)
            return None if job is None else job.view()

    def _run(self, job: Job, kind: Kind) -> None:
        with self._lock:
            job.state = "running"
        started = time.monotonic()
        try:
            answer = kind.run(job.body, Context(job_id=job.id, gate=self.gate))
            if not isinstance(answer, dict):
                raise TypeError(f"{kind.name} answered {type(answer).__name__}, not a dict")
            answer = dict(answer)
            batch, ready = answer.pop("batch", None), answer.pop("ready", None)
            with self._lock:
                job.state, job.result = "done", answer
                job.batch = batch if isinstance(batch, str) else None
                job.ready = ready if isinstance(ready, bool) else None
                job.status = 200
        except Refused as exc:
            with self._lock:
                job.state, job.message, job.status, job.batch = "failed", str(exc), exc.status, exc.batch
        except ProviderError as exc:  # its message names the provider and status only
            log.warning("%s job: %s", kind.name, exc)
            with self._lock:
                job.state, job.message, job.status = "failed", f"{exc} Try again later.", 502
        except Exception:
            log.exception("%s job failed", kind.name)
            with self._lock:
                job.state, job.message, job.status = "failed", "The drawing failed. Try again.", 500
        finally:
            with self._lock:
                job.finished = self._clock()
                job.body = {}  # pictures and prompts aren't kept past the run
            log.info("%s job -> %s %s in %.1fs", kind.name, job.state, job.status, time.monotonic() - started)

    def close(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
