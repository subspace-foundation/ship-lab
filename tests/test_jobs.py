# SPDX-License-Identifier: GPL-2.0-only
import unittest

from shiplab import limits
from shiplab.errors import Refused
from shiplab.jobs import Jobs
from shiplab.kinds import Kind
from shiplab.paid import Gate


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class Later:
    """Runs submitted jobs only when told to."""

    def __init__(self):
        self.waiting = []

    def __call__(self, fn, *args):
        self.waiting.append((fn, args))

    def run_all(self):
        while self.waiting:
            fn, args = self.waiting.pop(0)
            fn(*args)


def jobs_with(kinds, **kw):
    clock, later = Clock(), Later()
    jobs = Jobs(kinds, Gate(env={}), clock=clock, submit=later, **kw)
    return jobs, clock, later


class JobsTest(unittest.TestCase):
    def test_lifecycle(self):
        states = []

        def run(body, ctx):
            states.append(jobs.get(ctx.job_id)["state"])
            return {"sheet": "AAAA", "seen": body["n"], "batch": "tok", "ready": True}

        jobs, clock, later = jobs_with({"echo": Kind("echo", run)})
        job_id = jobs.start({"kind": "echo", "n": 3})
        self.assertEqual(jobs.get(job_id), {"id": job_id, "kind": "echo", "state": "queued"})
        later.run_all()
        self.assertEqual(states, ["running"])
        self.assertEqual(
            jobs.get(job_id),
            {
                "id": job_id,
                "kind": "echo",
                "state": "done",
                "result": {"sheet": "AAAA", "seen": 3},
                "batch": "tok",
                "ready": True,
            },
        )

    def test_a_refusal_fails_the_job_with_its_message(self):
        def run(body, ctx):
            raise Refused(429, "Busy, try again.", batch="again")

        jobs, clock, later = jobs_with({"busy": Kind("busy", run)})
        job_id = jobs.start({"kind": "busy"})
        later.run_all()
        self.assertEqual(
            jobs.get(job_id),
            {
                "id": job_id,
                "kind": "busy",
                "state": "failed",
                "message": "Busy, try again.",
                "status": 429,
                "batch": "again",
            },
        )

    def test_an_unexpected_error_says_nothing_of_itself(self):
        def run(body, ctx):
            raise ValueError("secret detail /etc/thing")

        jobs, clock, later = jobs_with({"bad": Kind("bad", run)})
        job_id = jobs.start({"kind": "bad"})
        with self.assertLogs("shiplab.jobs", "ERROR"):
            later.run_all()
        view = jobs.get(job_id)
        self.assertEqual((view["state"], view["status"]), ("failed", 500))
        self.assertNotIn("secret", view["message"])

    def test_results_expire(self):
        jobs, clock, later = jobs_with({"echo": Kind("echo", lambda b, c: {})})
        job_id = jobs.start({"kind": "echo"})
        clock.t += limits.RESULT_TTL * 2
        self.assertEqual(jobs.get(job_id)["state"], "queued", "a job not yet run never expires")
        later.run_all()
        clock.t += limits.RESULT_TTL - 1
        self.assertEqual(jobs.get(job_id)["state"], "done")
        clock.t += 1
        self.assertIsNone(jobs.get(job_id))

    def test_the_request_is_not_kept_after_the_run(self):
        jobs, clock, later = jobs_with({"echo": Kind("echo", lambda b, c: {})})
        job_id = jobs.start({"kind": "echo", "prompt": "a ship"})
        later.run_all()
        self.assertEqual(jobs._jobs[job_id].body, {})

    def test_an_unregistered_kind_is_501(self):
        jobs, _, later = jobs_with({})
        for kind in ["render", "ship", "tripo", "nothing"]:
            with self.subTest(kind=kind), self.assertRaises(Refused) as caught:
                jobs.start({"kind": kind})
            self.assertEqual(caught.exception.status, 501)
        self.assertEqual(later.waiting, [])

    def test_a_bad_kind_name_is_400(self):
        jobs, _, _ = jobs_with({})
        for body in [{}, {"kind": 3}, {"kind": ""}, {"kind": "Render"}, {"kind": "../x"}, {"kind": "a" * 40}]:
            with self.subTest(body=body), self.assertRaises(Refused) as caught:
                jobs.start(body)
            self.assertEqual(caught.exception.status, 400)

    def test_descriptions_are_checked_before_queuing(self):
        jobs, _, later = jobs_with({"echo": Kind("echo", lambda b, c: {})})
        for prompt in ["x" * (limits.MAX_PROMPT + 1), "bell\x07", "del\x7f", 12, ["a"]]:
            with self.subTest(prompt=prompt), self.assertRaises(Refused) as caught:
                jobs.start({"kind": "echo", "prompt": prompt})
            self.assertEqual(caught.exception.status, 400)
        jobs.start({"kind": "echo", "prompt": "x" * limits.MAX_PROMPT})
        jobs.start({"kind": "echo", "prompt": "two\nlines\tand a tab"})
        self.assertEqual(len(later.waiting), 2)

    def test_a_kinds_check_runs_before_queuing(self):
        def check(body):
            if "sheet" not in body:
                raise Refused(400, "Send the sheet.")

        jobs, _, later = jobs_with({"front": Kind("front", lambda b, c: {}, check)})
        with self.assertRaises(Refused):
            jobs.start({"kind": "front"})
        self.assertEqual(later.waiting, [])
        jobs.start({"kind": "front", "sheet": "x"})
        self.assertEqual(len(later.waiting), 1)

    def test_a_full_store_drops_the_oldest_finished_job(self):
        jobs, clock, later = jobs_with({"echo": Kind("echo", lambda b, c: {})}, max_jobs=2)
        first = jobs.start({"kind": "echo"})
        clock.t += 1
        second = jobs.start({"kind": "echo"})
        later.run_all()
        third = jobs.start({"kind": "echo"})
        self.assertIsNone(jobs.get(first))
        self.assertIsNotNone(jobs.get(second))
        self.assertIsNotNone(jobs.get(third))

    def test_a_store_full_of_unfinished_jobs_is_busy(self):
        jobs, clock, later = jobs_with({"echo": Kind("echo", lambda b, c: {})}, max_jobs=2)
        jobs.start({"kind": "echo"})
        jobs.start({"kind": "echo"})
        with self.assertRaises(Refused) as caught:
            jobs.start({"kind": "echo"})
        self.assertEqual(caught.exception.status, 503)


if __name__ == "__main__":
    unittest.main()
