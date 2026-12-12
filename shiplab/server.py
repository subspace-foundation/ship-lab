# SPDX-License-Identifier: GPL-2.0-only
"""The HTTP API, on the loopback interface only.

POST /jobs        {"kind": ..., ...}  -> 202 {"ok": true, "id"}
                                      -> 4xx/5xx {"ok": false, "message"} (501: a kind this worker lacks)
GET  /jobs/{id}   -> 200 {"ok": true, "id", "kind", "state": queued|running|done|failed,
                          "result"?, "message"?, "status"?, "batch"?, "ready"?}
                  -> 404 when unknown or expired (results are kept RESULT_TTL after they finish)
GET  /health      -> 200 {"ok": true, "kinds": [...], "providers": {"pixellab", "tripo", "blender": bool}}
"""

import argparse
import contextlib
import ipaddress
import json
import logging
import os
import re
import socket
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import kinds as kind_modules
from . import limits
from .errors import Refused
from .jobs import Jobs
from .paid import Gate

log = logging.getLogger("shiplab")
DEFAULT_PORT = 8790
JOB_PATH = re.compile(r"^/jobs/([A-Za-z0-9_-]{1,64})$")
READ_TIMEOUT = 30.0  # seconds a request may take to arrive
BLENDER_ENV = "SHIPLAB_BLENDER"


def blender_ready(env=None) -> bool:
    """Whether SHIPLAB_BLENDER names a program this worker can run."""
    path = (os.environ if env is None else env).get(BLENDER_ENV, "").strip()
    return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def health(jobs: Jobs) -> dict:
    gate = jobs.gate
    return {
        "ok": True,
        "kinds": sorted(jobs.kinds),
        "providers": {"pixellab": gate.ready("pixellab"), "tripo": gate.ready("tripo"), "blender": blender_ready()},
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "shiplab"
    jobs: Jobs  # set on the subclass make_server builds
    # The whole request (its headers and body) must arrive within `timeout` seconds. StreamRequestHandler
    # also puts it on the socket, which drops a client that stops sending; the deadline in setup() drops
    # one that keeps sending a byte at a time. One request per connection (HTTP/1.0).
    timeout = READ_TIMEOUT

    def setup(self) -> None:
        super().setup()
        self._read = threading.Event()
        self._deadline = threading.Timer(self.timeout, self._too_slow)
        self._deadline.daemon = True
        self._deadline.start()

    def _too_slow(self) -> None:
        if not self._read.is_set():
            with contextlib.suppress(OSError):
                self.connection.shutdown(socket.SHUT_RDWR)

    def finish(self) -> None:
        self._deadline.cancel()
        super().finish()

    def _allowed(self) -> bool:
        """Only the site service, on this machine, by address. A browser on this machine (or a page that
        rebinds its own name to 127.0.0.1) sends an Origin, or a Host that isn't ours: both are refused."""
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
        if self.headers.get("Origin") is not None or (self.headers.get("Host") or "").lower() not in hosts:
            self.close_connection = True
            self._reply(403, {"ok": False, "message": "Forbidden."})
            return False
        return True

    def _reply(self, status: int, payload: dict) -> None:
        self._read.set()  # answering: nothing more is read
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _not_found(self, message: str = "Not found.") -> None:
        self._reply(404, {"ok": False, "message": message})

    def do_GET(self) -> None:  # noqa: N802
        self._read.set()
        if not self._allowed():
            return
        if self.path == "/health":
            self._reply(200, health(self.jobs))
            return
        match = JOB_PATH.match(self.path)
        if match is None:
            self._not_found()
            return
        view = self.jobs.get(match.group(1))
        if view is None:
            self._not_found("No such job: it may have expired.")
            return
        self._reply(200, {"ok": True, **view})

    def do_POST(self) -> None:  # noqa: N802
        if not self._allowed():
            return
        # The kind may be named in the address (`/jobs?kind=render`), so a kind that takes large requests
        # gets its own limit before the body is read; every other request is held to 3 MB.
        path, _, query = self.path.partition("?")
        if path != "/jobs":
            self._not_found()
            return
        asked = urllib.parse.parse_qs(query, keep_blank_values=True)
        if set(asked) - {"kind"} or len(asked.get("kind", [])) > 1:
            self.close_connection = True  # the body is left unread
            self._reply(400, {"ok": False, "message": "The address may only name the kind: /jobs?kind=..."})
            return
        named = asked.get("kind", [None])[0]
        try:
            length = int(self.headers.get("Content-Length") or "")
        except ValueError:
            length = -1
        if length < 0:
            self._reply(411, {"ok": False, "message": "Send the request's length."})
            return
        if length > self.jobs.max_body(named):
            self.close_connection = True
            self._reply(413, {"ok": False, "message": "Request too large."})
            return
        try:
            raw = self.rfile.read(length)
            self._read.set()
            if len(raw) != length:
                return  # the deadline cut it short: nothing to answer
            body = json.loads(raw or b"null")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            self._reply(400, {"ok": False, "message": "Send a JSON object."})
            return
        if named is not None and body.get("kind") != named:
            self._reply(400, {"ok": False, "message": "The address and the request name different kinds."})
            return
        if named is None and length > limits.MAX_BODY:
            self._reply(413, {"ok": False, "message": "Request too large."})
            return
        try:
            job_id = self.jobs.start(body, size=length)
        except Refused as exc:
            payload = {"ok": False, "message": str(exc)}
            if exc.batch:
                payload["batch"] = exc.batch
            self._reply(exc.status, payload)
            return
        self._reply(202, {"ok": True, "id": job_id})

    def log_message(self, *args) -> None:  # nothing from requests is logged: bodies hold prompts and pictures
        pass


def make_server(
    host: str = "127.0.0.1", port: int = DEFAULT_PORT, jobs: Jobs | None = None, read_timeout: float = READ_TIMEOUT
) -> ThreadingHTTPServer:
    """The server, bound but not yet serving. Refuses any address that isn't loopback."""
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    if not loopback:
        raise ValueError("The worker listens on the loopback interface only (127.0.0.1 or ::1).")
    if jobs is None:
        jobs = Jobs(kind_modules.load(), Gate())
    handler = type("BoundHandler", (Handler,), {"jobs": jobs, "timeout": read_timeout})
    server_class = ThreadingHTTPServer
    if ":" in host:
        server_class = type("V6Server", (ThreadingHTTPServer,), {"address_family": socket.AF_INET6})
    server = server_class((host, port), handler)
    server.daemon_threads = True
    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="shiplab", description="Ship Lab worker (loopback HTTP API).")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    try:
        server = make_server(args.host, args.port)
    except ValueError as exc:
        parser.error(str(exc))
    jobs = server.RequestHandlerClass.jobs
    jobs.startup()
    status = health(jobs)
    log.info(
        "listening on %s:%d; kinds: %s; paid: pixellab %s, tripo %s",
        args.host,
        args.port,
        ", ".join(status["kinds"]) or "none yet",
        *("on" if status["providers"][p] else "off" for p in ("pixellab", "tripo")),
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        jobs.close()
