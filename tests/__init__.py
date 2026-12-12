# SPDX-License-Identifier: GPL-2.0-only
"""Tests make no network requests: every socket connection off this machine is refused here, before any
test module is imported. A fake provider on the loopback interface stands in for the paid services.

Nor do they write in the checkout: the worker's state folder (render folders, ledgers made without a path)
is a temporary folder for the whole run."""

import atexit
import ipaddress
import os
import shutil
import socket
import tempfile

_state = tempfile.mkdtemp(prefix="shiplab-tests-")
os.environ["SHIPLAB_STATE_DIR"] = _state
atexit.register(shutil.rmtree, _state, True)

_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex


class NetworkRefused(OSError):
    pass


def _local(sock: socket.socket, address) -> bool:
    if sock.family == getattr(socket, "AF_UNIX", object()):
        return True
    host = address[0] if isinstance(address, tuple) else address
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def _guarded(original):
    def connect(sock, address):
        if not _local(sock, address):
            raise NetworkRefused(f"tests may not reach {address!r}")
        return original(sock, address)

    return connect


socket.socket.connect = _guarded(_connect)
socket.socket.connect_ex = _guarded(_connect_ex)
