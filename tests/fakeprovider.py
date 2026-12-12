# SPDX-License-Identifier: GPL-2.0-only
"""A fake paid provider on the loopback interface, and a probe kind that makes one paid call to it."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from shiplab import providers
from shiplab.kinds import Kind


class FakeProvider:
    """Answers every request with `answer` (JSON) and remembers what it was asked."""

    def __init__(self, answer: dict | None = None, status: int = 200):
        self.requests: list[dict] = []
        self.answer = answer if answer is not None else {"image": "ok"}
        self.status = status
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def _any(self):
                length = int(self.headers.get("Content-Length") or 0)
                fake.requests.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                        "body": json.loads(self.rfile.read(length) or b"null"),
                    }
                )
                data = json.dumps(fake.answer).encode()
                self.send_response(fake.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _any  # noqa: N815 (http.server names)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self._thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)

    def __enter__(self):
        self._thread.start()
        self._saved = dict(providers.BASE_URLS)
        for name in providers.BASE_URLS:
            providers.BASE_URLS[name] = self.url
        return self

    def __exit__(self, *exc):
        providers.BASE_URLS.clear()
        providers.BASE_URLS.update(self._saved)
        self.server.shutdown()
        self.server.server_close()


def probe_kind(provider: str = "pixellab", endpoint: str = "create-image-pixflux") -> Kind:
    """A kind whose job is one paid call, as the provider kinds' jobs are."""

    def run(body, ctx):
        with ctx.gate.call(provider, endpoint, ctx.job_id) as key:
            answer = providers.request(provider, "POST", f"/v2/{endpoint}", key, {"description": body.get("prompt")})
        return {"answer": answer}

    return Kind("probe", run)


def env(**extra) -> dict:
    """An environment with paid drawing set up, plus `extra` (a value of None removes the name)."""
    base = {
        "SHIPLAB_PIXELLAB_KEY": "test-pixellab-key",
        "SHIPLAB_TRIPO_KEY": "test-tripo-key",
        "SHIPLAB_DAILY_CAP_USD": "3",
        "SHIPLAB_MONTHLY_CAP_USD": "30",
    }
    for name, value in extra.items():
        if value is None:
            base.pop(name, None)
        else:
            base[name] = value
    return base
