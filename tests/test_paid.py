# SPDX-License-Identifier: GPL-2.0-only
import datetime
import json
import os
import tempfile
import threading
import unittest

from shiplab import paid
from shiplab.errors import Refused
from shiplab.jobs import Jobs
from tests.fakeprovider import FakeProvider, env, probe_kind

NOW = datetime.datetime(2026, 12, 12, 9, 30, tzinfo=datetime.UTC)


class Clock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def row(provider="pixellab", endpoint="create-image-pixflux", usd=0.05, at="2026-12-12T08:00:00Z", job="j"):
    return {"provider": provider, "endpoint": endpoint, "usd": usd, "job": job, "at": at}


class PaidTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.ledger = os.path.join(self.dir.name, "state", "paid-ledger.jsonl")
        self.clock = Clock()

    def tearDown(self):
        self.dir.cleanup()

    def gate(self, environment=None, **kw) -> paid.Gate:
        return paid.Gate(
            env=env() if environment is None else environment,
            ledger_path=self.ledger,
            now=lambda: NOW,
            clock=self.clock,
            **kw,
        )

    def write_ledger(self, rows):
        os.makedirs(os.path.dirname(self.ledger), exist_ok=True)
        with open(self.ledger, "w") as f:
            for r in rows:
                f.write((r if isinstance(r, str) else json.dumps(r)) + "\n")

    def ledger_rows(self):
        if not os.path.exists(self.ledger):
            return []
        with open(self.ledger) as f:
            return [json.loads(line) for line in f if line.strip()]

    def run_probe(self, gate, provider="pixellab", endpoint="create-image-pixflux", fake=None):
        """One probe job, run on this thread, against a fake provider; (the job's view, the fake)."""
        fake = fake or FakeProvider()
        with fake:
            jobs = Jobs({"probe": probe_kind(provider, endpoint)}, gate, submit=lambda fn, *a: fn(*a))
            view = jobs.get(jobs.start({"kind": "probe", "prompt": "a red interceptor"}))
        return view, fake

    # --- off unless set up ------------------------------------------------------------------------

    def test_refuses_without_a_key_or_caps_and_makes_no_request(self):
        for name, value in [
            ("SHIPLAB_PIXELLAB_KEY", None),
            ("SHIPLAB_PIXELLAB_KEY", "  "),
            ("SHIPLAB_DAILY_CAP_USD", None),
            ("SHIPLAB_MONTHLY_CAP_USD", None),
            ("SHIPLAB_DAILY_CAP_USD", "0"),
            ("SHIPLAB_DAILY_CAP_USD", "-1"),
            ("SHIPLAB_MONTHLY_CAP_USD", "lots"),
            ("SHIPLAB_MONTHLY_CAP_USD", "nan"),
            ("SHIPLAB_DAILY_CAP_USD", "inf"),
        ]:
            with self.subTest(name=name, value=value):
                gate = self.gate(env(**{name: value}))
                self.assertFalse(gate.ready("pixellab"))
                view, fake = self.run_probe(gate)
                self.assertEqual((view["state"], view["status"]), ("failed", 503))
                self.assertEqual(fake.requests, [], "no outbound request")
                self.assertEqual(self.ledger_rows(), [])

    def test_each_provider_needs_its_own_key(self):
        gate = self.gate(env(SHIPLAB_TRIPO_KEY=None))
        self.assertTrue(gate.ready("pixellab"))
        self.assertFalse(gate.ready("tripo"))
        self.assertFalse(gate.ready("meshy"))

    def test_a_call_writes_the_ledger_first_then_asks_the_provider(self):
        gate = self.gate()
        seen = []

        def run(body, ctx):
            with ctx.gate.call("pixellab", "create-image-pixflux", ctx.job_id) as key:
                seen.append((key, self.ledger_rows()))
            return {}

        from shiplab.kinds import Kind

        jobs = Jobs({"probe": Kind("probe", run)}, gate, submit=lambda fn, *a: fn(*a))
        job_id = jobs.start({"kind": "probe"})
        key, rows = seen[0]
        self.assertEqual(key, "test-pixellab-key")
        self.assertEqual(
            rows,
            [
                {
                    "provider": "pixellab",
                    "endpoint": "create-image-pixflux",
                    "usd": 0.05,
                    "job": job_id,
                    "at": "2026-12-12T09:30:00Z",
                }
            ],
        )

    def test_a_paid_job_reaches_the_provider_with_the_key(self):
        view, fake = self.run_probe(self.gate())
        self.assertEqual(view["state"], "done", view)
        self.assertEqual(view["result"], {"answer": {"image": "ok"}})
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(fake.requests[0]["path"], "/v2/create-image-pixflux")
        self.assertEqual(fake.requests[0]["auth"], "Bearer test-pixellab-key")
        self.assertNotIn("test-pixellab-key", json.dumps(view), "the key is never returned")

    def test_a_failed_call_still_counts(self):
        with self.assertLogs("shiplab.jobs", "WARNING"):
            view, fake = self.run_probe(self.gate(), fake=FakeProvider({"error": "test-pixellab-key bad"}, status=500))
        self.assertEqual((view["state"], view["status"]), ("failed", 502))
        self.assertEqual(view["message"], "The pixellab service answered 500. Try again later.")
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(len(self.ledger_rows()), 1)
        self.assertNotIn("test-pixellab-key", json.dumps(view))

    # --- caps -------------------------------------------------------------------------------------

    def test_refuses_at_the_daily_cap(self):
        self.write_ledger([row(usd=1.0), row(usd=1.0), row(usd=0.96), row(usd=5.0, at="2026-12-11T23:59:59Z")])
        view, fake = self.run_probe(self.gate())
        self.assertEqual((view["state"], view["status"]), ("failed", 429))
        self.assertIn("Today's", view["message"])
        self.assertEqual(fake.requests, [])
        self.assertEqual(len(self.ledger_rows()), 4, "a refused call writes no row")

    def test_up_to_the_daily_cap_is_allowed(self):
        self.write_ledger([row(usd=1.0), row(usd=1.0), row(usd=0.95)])
        view, fake = self.run_probe(self.gate())
        self.assertEqual(view["state"], "done", view)
        self.assertEqual(len(fake.requests), 1)

    def test_refuses_at_the_monthly_cap(self):
        days = [row(usd=2.5, at=f"2026-12-{d:02d}T12:00:00Z") for d in range(1, 12)]  # 27.50 before today
        days += [row(usd=2.48, at="2026-12-12T01:00:00Z"), row(usd=9.0, at="2026-11-30T12:00:00Z")]
        self.write_ledger(days)
        view, fake = self.run_probe(self.gate())
        self.assertEqual((view["state"], view["status"]), ("failed", 429))
        self.assertIn("month", view["message"])
        self.assertEqual(fake.requests, [])

    def test_refuses_at_the_tripo_sub_cap(self):
        self.write_ledger([row("tripo", "text-to-model", 0.20) for _ in range(5)])
        view, fake = self.run_probe(self.gate(), "tripo", "text-to-model")
        self.assertEqual((view["state"], view["status"]), ("failed", 429))
        self.assertIn("3D", view["message"])
        self.assertEqual(fake.requests, [])
        # PixelLab isn't held by Tripo's count.
        self.clock.t += 100
        view, _ = self.run_probe(self.gate())
        self.assertEqual(view["state"], "done", view)

    def test_the_tripo_sub_cap_is_set_by_its_variable(self):
        self.write_ledger([row("tripo", "text-to-model", 0.20) for _ in range(5)])
        view, fake = self.run_probe(self.gate(env(SHIPLAB_TRIPO_DAILY_CAP="6")), "tripo", "text-to-model")
        self.assertEqual(view["state"], "done", view)
        self.assertEqual(self.gate(env(SHIPLAB_TRIPO_DAILY_CAP="no")).tripo_cap(), 5)
        self.assertEqual(self.gate(env(SHIPLAB_TRIPO_DAILY_CAP="0")).tripo_cap(), 0)

    def test_an_unreadable_ledger_line_counts_at_the_highest_cost(self):
        self.write_ledger(['{"provider": "pixel', row(usd=2.79)])
        self.assertAlmostEqual(self.gate().spent()["today"], 2.99)
        view, fake = self.run_probe(self.gate())
        self.assertEqual(view["status"], 429)
        self.assertEqual(fake.requests, [])

    def test_a_torn_tail_is_ended_before_the_next_row(self):
        # Four Tripo models today, then a crash mid-write: the fifth must still be counted as one.
        self.write_ledger([row("tripo", "text-to-model", 0.20) for _ in range(4)])
        with open(self.ledger, "a") as f:
            f.write('{"provider": "tripo", "endp')
        gate = self.gate(env(SHIPLAB_DAILY_CAP_USD="10"))
        with gate.call("tripo", "text-to-model", "fifth"):
            pass
        with open(self.ledger) as f:
            lines = f.read().splitlines()
        self.assertEqual(len(lines), 6)
        self.assertEqual(json.loads(lines[-1])["job"], "fifth")
        self.assertEqual(gate.spent()["tripo_today"], 5)
        self.clock.t += 100
        with self.assertRaises(Refused) as caught:
            with gate.call("tripo", "text-to-model", "sixth"):
                pass
        self.assertIn("3D", str(caught.exception))

    def test_a_whole_ledger_gets_no_blank_lines(self):
        gate = self.gate(gap=0)
        for job in "ab":
            with gate.call("pixellab", "edit-image", job):
                pass
        with open(self.ledger) as f:
            self.assertEqual(f.read().count("\n\n"), 0)

    def test_refuses_when_the_ledger_is_unwritable(self):
        gate = self.gate()

        def full_disk(row):
            raise OSError(28, "No space left on device")

        gate._append = full_disk
        with self.assertLogs("shiplab.paid", "ERROR"):
            view, fake = self.run_probe(gate)
        self.assertEqual((view["state"], view["status"]), ("failed", 503))
        self.assertIn("can't be written", view["message"])
        self.assertEqual(fake.requests, [])

    def test_refuses_when_the_ledger_has_no_folder(self):
        blocker = os.path.join(self.dir.name, "not-a-folder")
        with open(blocker, "w") as f:
            f.write("x")
        self.ledger = os.path.join(blocker, "paid-ledger.jsonl")  # its folder is a file
        with self.assertLogs("shiplab.paid", "ERROR"):
            view, fake = self.run_probe(self.gate())
        self.assertEqual((view["state"], view["status"]), ("failed", 503))
        self.assertIn("ledger", view["message"])
        self.assertEqual(fake.requests, [])

    def test_an_unpriced_endpoint_is_refused(self):
        view, fake = self.run_probe(self.gate(), "pixellab", "something-new")
        self.assertEqual(view["state"], "failed")
        self.assertEqual(fake.requests, [])
        self.assertEqual(self.ledger_rows(), [])

    # --- pacing -----------------------------------------------------------------------------------

    def test_the_gap_holds_between_calls(self):
        gate = self.gate()
        view, fake = self.run_probe(gate)
        self.assertEqual(view["state"], "done")
        self.clock.t += 14.9
        view, fake = self.run_probe(gate)
        self.assertEqual((view["state"], view["status"]), ("failed", 429))
        self.assertIn("1 s", view["message"])
        self.assertEqual(fake.requests, [])
        self.clock.t += 0.1
        view, fake = self.run_probe(gate)
        self.assertEqual(view["state"], "done", view)
        self.assertEqual(len(self.ledger_rows()), 2)

    def test_the_gap_runs_from_the_end_of_a_call(self):
        gate = self.gate()
        with gate.call("pixellab", "create-image-pixflux", "a"):
            self.clock.t += 60  # a long call
        self.clock.t += 10
        with self.assertRaises(Refused) as caught:
            with gate.call("pixellab", "create-image-pixflux", "b"):
                pass
        self.assertEqual(caught.exception.status, 429)

    def test_one_paid_call_at_a_time(self):
        gate = self.gate(gap=0)
        inside, leave = threading.Event(), threading.Event()

        def hold():
            with gate.call("pixellab", "create-image-pixflux", "a"):
                inside.set()
                leave.wait(5)

        t = threading.Thread(target=hold)
        t.start()
        try:
            self.assertTrue(inside.wait(5))
            with self.assertRaises(Refused) as caught:
                with gate.call("tripo", "text-to-model", "b"):
                    pass
            self.assertEqual(caught.exception.status, 429)
            self.assertEqual(len(self.ledger_rows()), 1)
        finally:
            leave.set()
            t.join()
        with gate.call("tripo", "text-to-model", "c"):
            pass
        self.assertEqual(len(self.ledger_rows()), 2)

    def test_the_ledger_defaults_to_the_state_folder(self):
        self.assertEqual(paid.Gate(env={"SHIPLAB_STATE_DIR": "/srv/x"}).ledger_path, "/srv/x/paid-ledger.jsonl")
        self.assertEqual(
            paid.Gate(env={"STATE_DIRECTORY": "/var/lib/shiplab"}).ledger_path, "/var/lib/shiplab/paid-ledger.jsonl"
        )


if __name__ == "__main__":
    unittest.main()
