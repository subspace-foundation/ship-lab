# SPDX-License-Identifier: GPL-2.0-only
import http.client
import json
import os
import socket
import tempfile
import threading
import time
import unittest

from shiplab import limits
from shiplab.jobs import Jobs
from shiplab.paid import Gate
from shiplab.server import make_server
from tests.fakeprovider import FakeProvider, env, probe_kind


class ServerTest(unittest.TestCase):
    def start(self, environment):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        gate = Gate(env=environment, ledger_path=os.path.join(self.dir.name, "ledger.jsonl"), gap=0)
        self.jobs = Jobs({"probe": probe_kind()}, gate)
        self.server = make_server("127.0.0.1", 0, self.jobs, read_timeout=0.3)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        thread.start()

        def stop():
            self.server.shutdown()
            self.server.server_close()
            self.jobs.close()

        self.addCleanup(stop)

    def ask(self, method, path, body=None, raw=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        try:
            data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
            conn.request(method, path, body=data, headers=headers or {})
            answer = conn.getresponse()
            return answer.status, json.loads(answer.read())
        finally:
            conn.close()

    def wait_for(self, job_id):
        for _ in range(200):
            status, view = self.ask("GET", f"/jobs/{job_id}")
            self.assertEqual(status, 200)
            if view["state"] in ("done", "failed"):
                return view
            time.sleep(0.02)
        self.fail("the job didn't finish")

    def test_health(self):
        self.start(env(SHIPLAB_TRIPO_KEY=None))
        status, body = self.ask("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(
            body, {"ok": True, "kinds": ["probe"], "providers": {"pixellab": True, "tripo": False, "blender": False}}
        )

    def test_a_job_through_the_api(self):
        self.start(env())
        with FakeProvider({"image": "drawn"}) as fake:
            status, body = self.ask("POST", "/jobs", {"kind": "probe", "prompt": "a blue fighter"})
            self.assertEqual(status, 202)
            view = self.wait_for(body["id"])
        self.assertEqual(
            view,
            {"ok": True, "id": body["id"], "kind": "probe", "state": "done", "result": {"answer": {"image": "drawn"}}},
        )
        self.assertEqual(fake.requests[0]["body"], {"description": "a blue fighter"})

    def test_paid_drawing_off_makes_no_request(self):
        self.start(env(SHIPLAB_PIXELLAB_KEY=None))
        with FakeProvider() as fake:
            status, body = self.ask("POST", "/jobs", {"kind": "probe"})
            view = self.wait_for(body["id"])
        self.assertEqual((view["state"], view["status"]), ("failed", 503))
        self.assertEqual(fake.requests, [])

    def test_an_unregistered_kind_is_501(self):
        self.start(env())
        for kind in ["render", "ship", "front", "graphic", "turn", "part", "tripo"]:
            status, body = self.ask("POST", "/jobs", {"kind": kind})
            self.assertEqual(status, 501, kind)
            self.assertFalse(body["ok"])

    def test_bad_requests(self):
        self.start(env())
        self.assertEqual(self.ask("POST", "/jobs", raw=b"not json")[0], 400)
        self.assertEqual(self.ask("POST", "/jobs", raw=b"[1, 2]")[0], 400)
        self.assertEqual(self.ask("POST", "/jobs", {"kind": "probe", "prompt": "x" * 501})[0], 400)
        self.assertEqual(self.ask("POST", "/other", {})[0], 404)
        self.assertEqual(self.ask("GET", "/jobs/nope")[0], 404)
        self.assertEqual(self.ask("GET", "/jobs/../health")[0], 404)
        self.assertEqual(self.ask("GET", "/")[0], 404)

    def big(self, max_body=8 * 1024 * 1024):
        from shiplab.kinds import Kind

        self.jobs.kinds["big"] = Kind("big", lambda body, ctx: {"size": len(body["pad"])}, max_body=max_body)
        return "x" * (4 * 1024 * 1024)

    def test_a_large_request_names_its_kind_in_the_address(self):
        self.start(env())
        pad = self.big()
        status, body = self.ask("POST", "/jobs?kind=big", {"kind": "big", "pad": pad})
        self.assertEqual(status, 202, body)
        self.assertEqual(self.wait_for(body["id"])["result"], {"size": len(pad)})

    def test_a_large_request_that_names_no_kind_is_refused_before_it_is_read(self):
        self.start(env())
        self.big()
        length = str(4 * 1024 * 1024 + 100)
        status, body = self.ask("POST", "/jobs", raw=b"", headers={"Content-Length": length})
        self.assertEqual(status, 413)
        status, body = self.ask("POST", "/jobs?kind=probe", raw=b"", headers={"Content-Length": length})
        self.assertEqual(status, 413, "the named kind's own limit")

    def test_the_address_and_body_must_agree(self):
        self.start(env())
        pad = self.big()
        status, body = self.ask("POST", "/jobs?kind=big", {"kind": "probe", "pad": pad})
        self.assertEqual((status, body["message"]), (400, "The address and the request name different kinds."))
        for path in ("/jobs?kind=big&kind=big", "/jobs?other=1", "/jobs?kind=big&x"):
            status, _ = self.ask("POST", path, {"kind": "big", "pad": ""})
            self.assertEqual(status, 400, path)
        status, body = self.ask("POST", "/jobs?kind=%62ig", {"kind": "big", "pad": pad})
        self.assertEqual(status, 202, "a percent-encoded kind is the same kind")
        status, _ = self.ask("POST", "/jobs?kind=%62ig", {"kind": "probe", "pad": ""})
        self.assertEqual(status, 400)
        status, _ = self.ask("POST", "/jobs?kind=big", {"kind": "big", "pad": "small"})
        self.assertEqual(status, 202, "a small request may name its kind too")

    def test_a_body_over_the_limit_is_413(self):
        self.start(env())
        status, body = self.ask("POST", "/jobs", raw=b"", headers={"Content-Length": str(limits.MAX_BODY + 1)})
        self.assertEqual(status, 413)

    def test_a_body_at_the_limit_is_read(self):
        self.start(env())
        padding = "x" * (limits.MAX_BODY - len(json.dumps({"kind": "nothing", "pad": ""})))
        raw = json.dumps({"kind": "nothing", "pad": padding}).encode()
        self.assertEqual(len(raw), limits.MAX_BODY)
        self.assertEqual(self.ask("POST", "/jobs", raw=raw)[0], 501)

    def test_a_foreign_host_or_any_origin_is_403(self):
        self.start(env())
        port = self.server.server_address[1]
        for headers in [
            {"Host": f"evil.example:{port}"},
            {"Host": "127.0.0.1"},
            {"Host": f"127.0.0.1:{port + 1}"},
            {"Host": f"127.0.0.1:{port}", "Origin": "http://127.0.0.1"},
            {"Host": f"localhost:{port}", "Origin": "null"},
        ]:
            with self.subTest(headers=headers):
                for method, path, body in [("POST", "/jobs", {"kind": "probe"}), ("GET", "/health", None)]:
                    status, answer = self.ask(method, path, body, headers=headers)
                    self.assertEqual(status, 403)
        self.assertEqual(self.jobs._jobs, {}, "no job was started")
        self.assertEqual(self.ask("GET", "/health", headers={"Host": f"localhost:{port}"})[0], 200)
        self.assertEqual(self.ask("GET", "/health", headers={"Host": f"LOCALHOST:{port}"})[0], 200)
        self.assertEqual(self.ask("GET", "/health", headers={"Host": f"[::1]:{port}"})[0], 200)
        self.assertEqual(self.ask("GET", "/health", headers={"Host": f"127.0.0.1:{port}"})[0], 200)
        self.assertEqual(self.ask("GET", "/health", headers={"Host": "[::1]"})[0], 403)

    def test_a_missing_host_is_403(self):
        self.start(env())
        with socket.create_connection(self.server.server_address, timeout=5) as s:
            s.sendall(b"GET /health HTTP/1.0\r\n\r\n")
            self.assertIn(b" 403 ", s.recv(1024).split(b"\r\n")[0] + b" ")

    def test_a_client_that_stops_sending_is_dropped(self):
        self.start(env())
        with socket.create_connection(self.server.server_address, timeout=5) as s:
            s.sendall(b"POST /jobs HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 100\r\n\r\n{")
            started = time.monotonic()
            while s.recv(1024):
                pass
            self.assertLess(time.monotonic() - started, 3, "closed after the read timeout")

    def test_a_client_that_sends_a_byte_at_a_time_is_dropped(self):
        self.start(env())  # read_timeout 0.3 s: the whole request must arrive in that time
        request = b"POST /jobs HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 100\r\n\r\n" + b"x" * 100
        with socket.create_connection(self.server.server_address, timeout=5) as s:
            started = time.monotonic()
            closed = False
            for byte in request:
                try:
                    s.sendall(bytes([byte]))
                except OSError:
                    closed = True
                    break
                time.sleep(0.05)  # each byte well inside the per-read timeout
                if time.monotonic() - started > 3:
                    break
            if not closed:
                s.settimeout(2)
                try:
                    closed = s.recv(1024) == b""
                except OSError:
                    closed = True
            self.assertTrue(closed, "the connection was closed")
            self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(self.jobs._jobs, {})

    def test_listens_on_loopback_only(self):
        for host in ["0.0.0.0", "::", "192.0.2.1", "example.com"]:
            with self.subTest(host=host), self.assertRaises(ValueError):
                make_server(host, 0, Jobs({}, Gate(env={})))


if __name__ == "__main__":
    unittest.main()
