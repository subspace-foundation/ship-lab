# SPDX-License-Identifier: GPL-2.0-only
"""Plain HTTPS requests to the paid providers. Only ever called inside paid.Gate.call.

BASE_URLS is fixed here. Tests point it at a fake provider on the loopback interface; there is no
setting for it, so a deployed worker only talks to the real providers.
"""

import ipaddress
import json
import urllib.error
import urllib.parse
import urllib.request

BASE_URLS = {
    "pixellab": "https://api.pixellab.ai",
    "tripo": "https://api.tripo3d.ai",
}
TIMEOUT = 120.0
MAX_ANSWER = 32 * 1024 * 1024


class ProviderError(RuntimeError):
    """A provider answered with an error, or not at all. The message never holds the key or the answer's body."""

    def __init__(self, provider: str, status: int | None, message: str):
        super().__init__(message)
        self.provider = provider
        self.status = status


def _url(provider: str, path: str) -> str:
    base = BASE_URLS.get(provider)
    if base is None:
        raise ProviderError(provider, None, "Unknown provider.")
    url = base.rstrip("/") + "/" + path.lstrip("/")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https":
        # Plain HTTP only to a fake provider on this machine (the tests).
        try:
            loopback = ipaddress.ip_address(parts.hostname or "").is_loopback
        except ValueError:
            loopback = False
        if parts.scheme != "http" or not loopback:
            raise ProviderError(provider, None, "Providers are reached over HTTPS only.")
    return url


def request(
    provider: str, method: str, path: str, key: str, payload: dict | None = None, timeout: float = TIMEOUT
) -> dict:
    """One JSON request to `provider`; its JSON answer. Raises ProviderError."""
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(_url(provider, path), data=data, method=method)  # noqa: S310 (checked in _url)
    req.add_header("Authorization", f"Bearer {key}")
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as answer:  # noqa: S310 (checked in _url)
            body = answer.read(MAX_ANSWER + 1)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise ProviderError(provider, exc.code, f"The {provider} service answered {exc.code}.") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ProviderError(provider, None, f"The {provider} service can't be reached.") from None
    if len(body) > MAX_ANSWER:
        raise ProviderError(provider, None, f"The {provider} service sent too much.")
    try:
        value = json.loads(body or b"{}")
    except ValueError:
        raise ProviderError(provider, None, f"The {provider} service sent something unreadable.") from None
    if not isinstance(value, dict):
        raise ProviderError(provider, None, f"The {provider} service sent something unreadable.")
    return value
