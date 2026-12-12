# SPDX-License-Identifier: GPL-2.0-only
import socket
import unittest

from tests import NetworkRefused


class NetworkGuardTest(unittest.TestCase):
    def test_off_machine_connections_are_refused(self):
        with socket.socket() as s, self.assertRaises(NetworkRefused):
            s.connect(("192.0.2.1", 443))  # TEST-NET-1: never routed

    def test_loopback_is_allowed(self):
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            with socket.socket() as client:
                client.connect(server.getsockname())
