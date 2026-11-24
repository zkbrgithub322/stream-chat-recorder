import ipaddress
import os
import socket
import unittest
from contextlib import ExitStack
from unittest.mock import patch

from lib import windows_proxy_clients as clients


class WindowsProxyClientTests(unittest.TestCase):
    def test_exact_frontend_names_and_core_ancestry(self):
        processes = {
            10: ("throne.exe", 0),
            11: ("thronecore.exe", 10),
            12: ("sing-box.exe", 11),
            13: ("xray.exe", 14),
            14: ("happ.exe", 0),
            15: ("incy-helper.exe", 0),
            16: ("xray.exe", 15),
            17: ("sing-box.exe", 999),
        }
        times = {10: 100, 11: 101, 12: 102, 13: 99, 14: 100, 15: 100, 16: 101}
        identify = clients._client_for_pid
        self.assertEqual(identify(10, processes, times.get), "Throne")
        self.assertEqual(identify(12, processes, times.get), "Throne")
        self.assertEqual(identify(14, processes, times.get), "Happ")
        for pid in (13, 15, 16, 17):
            with self.subTest(pid=pid):
                self.assertIsNone(identify(pid, processes, times.get))

    def test_listener_addresses_are_local_only(self):
        cases = {"0.0.0.0": "127.0.0.1", "127.0.0.8": "127.0.0.8", "::": "::1", "::1": "::1",
                 "::ffff:127.0.0.1": "127.0.0.1", "10.10.0.2": None, "fe80::1": None}
        for address, expected in cases.items():
            with self.subTest(address=address):
                self.assertEqual(clients._loopback_host(ipaddress.ip_address(address)), expected)

    @unittest.skipUnless(os.name == "nt", "Windows TCP table is unavailable")
    def test_windows_table_reads_ephemeral_listener_ports(self):
        with ExitStack() as sockets:
            ipv4 = sockets.enter_context(socket.socket(socket.AF_INET))
            ipv4.bind(("127.0.0.1", 0))
            ipv4.listen(1)
            expected = {clients.Listener("127.0.0.1", ipv4.getsockname()[1], "Throne")}
            if socket.has_ipv6:
                try:
                    ipv6 = sockets.enter_context(socket.socket(socket.AF_INET6))
                    ipv6.bind(("::1", 0))
                    ipv6.listen(1)
                except OSError:
                    pass
                else:
                    expected.add(clients.Listener("::1", ipv6.getsockname()[1], "Throne"))
            with patch.object(clients, "_process_snapshot", return_value={os.getpid(): ("throne.exe", 0)}):
                self.assertTrue(expected.issubset(clients.known_proxy_listeners()))


if __name__ == "__main__":
    unittest.main()
