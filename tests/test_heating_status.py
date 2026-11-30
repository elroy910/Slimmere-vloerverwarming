import os
import unittest
from datetime import datetime, timezone
from ipaddress import IPv4Network
from threading import Thread
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from heating import Schedule
from heating_status import MAX_CHECK_AGE, HeatingHealth, StatusServer, allowed_status_network


class StatusNetworkTests(unittest.TestCase):
    def test_default_and_private_lan_configuration(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(allowed_status_network())

        with patch.dict(os.environ, {
            "STATUS_BIND_IP": "192.168.178.10",
            "STATUS_ALLOWED_CIDR": "192.168.178.0/24",
        }, clear=True):
            self.assertEqual(allowed_status_network(), IPv4Network("192.168.178.0/24"))

    def test_invalid_or_unrestricted_lan_settings_are_rejected(self):
        for bind_ip, cidr in (
            ("192.168.178.10", ""), ("192.168.178.10", "192.168.0.0/24"),
            ("0.0.0.0", "0.0.0.0/0"), ("203.0.113.10", "203.0.113.0/24"),
        ):
            with self.subTest(bind_ip=bind_ip, cidr=cidr), patch.dict(os.environ, {
                "STATUS_BIND_IP": bind_ip, "STATUS_ALLOWED_CIDR": cidr,
            }, clear=True):
                with self.assertRaises(ValueError):
                    allowed_status_network()


class StatusHttpTests(unittest.TestCase):
    def setUp(self):
        self.health = HeatingHealth()
        self.checked_at = datetime(2026, 11, 30, 21, 17, tzinfo=timezone.utc)
        self.now = self.checked_at
        schedule = Schedule(215, 170)
        self.server = StatusServer(
            ("127.0.0.1", 0), self.health, IPv4Network("192.168.178.0/24"),
            lambda: schedule.window_at(self.now).label,
        )
        thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def test_lan_and_container_loopback_allowed(self):
        self.assertTrue(self.server.verify_request(None, ("192.168.178.20", 50000)))
        self.assertTrue(self.server.verify_request(None, ("127.0.0.1", 50000)))
        self.assertFalse(self.server.verify_request(None, ("192.168.179.20", 50000)))

    def test_health_endpoint_tracks_readiness_failure_and_recovery(self):
        for result, code, body in (
            (None, 503, "starting"), (True, 200, "healthy"),
            (False, 503, "unhealthy"), (True, 200, "healthy"),
        ):
            with self.subTest(expected=body):
                if result is not None:
                    self.health.record(result, self.checked_at)
                if code == 200:
                    with urlopen(self.url + "/healthz", timeout=2) as response:
                        self.assertEqual(response.status, code)
                        self.assertEqual(response.read().decode().strip(), body)
                else:
                    with self.assertRaises(HTTPError) as error:
                        urlopen(self.url + "/healthz", timeout=2)
                    with error.exception as response:
                        self.assertEqual(response.code, code)
                        self.assertEqual(response.read().decode().strip(), body)

    def test_stalled_scheduler_becomes_unhealthy(self):
        with patch("heating_status.monotonic", return_value=100):
            self.health.record(True, self.checked_at, 215)
        with patch("heating_status.monotonic", return_value=100 + MAX_CHECK_AGE):
            with self.assertRaises(HTTPError) as error:
                urlopen(self.url + "/healthz", timeout=2)
            with urlopen(self.url + "/", timeout=2) as page:
                self.assertIn("Unavailable", page.read().decode())
        with error.exception as response:
            self.assertEqual(response.code, 503)
            self.assertEqual(response.read(), b"stale\n")

    def test_page_keeps_showing_running_when_scheduler_is_unhealthy(self):
        self.health.record(False, self.checked_at)
        with urlopen(self.url + "/", timeout=2) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            page = response.read().decode()
        self.assertIn("Running", page)
        self.assertIn("Needs attention", page)
        self.assertIn("Unavailable", page)
        self.assertIn("21:17:00", page)

    def test_page_shows_reported_target_and_switches_range_at_the_boundary(self):
        self.health.record(True, self.checked_at, 215)
        with urlopen(self.url + "/", timeout=2) as response:
            page = response.read().decode()
        self.assertIn("Current set temperature</dt><dd>21.5 °C", page)
        self.assertIn("19:00–22:00 · Comfort", page)

        self.now = self.checked_at.replace(hour=22, minute=0)
        with urlopen(self.url + "/", timeout=2) as response:
            page = response.read().decode()
        self.assertIn("Current set temperature</dt><dd>21.5 °C", page)
        self.assertIn("22:00–06:00 · Low", page)

    def test_configuration_path_and_write_methods_are_unavailable(self):
        for request, status in (
            (Request(self.url + "/thermostat.env"), 404),
            (Request(self.url + "/", method="POST"), 501),
        ):
            with self.subTest(request=request), self.assertRaises(HTTPError) as error:
                urlopen(request, timeout=2)
            with error.exception as response:
                self.assertEqual(response.code, status)


if __name__ == "__main__":
    unittest.main()
