import argparse
import tempfile
import traceback
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import requests

import transit

FAKE_KEY = "FAKE-KEY-FOR-TESTS"


class KeySafetyTest(unittest.TestCase):
    def assert_no_leak(self, func):
        try:
            func()
        except transit.TransitError:
            self.assertNotIn(FAKE_KEY, traceback.format_exc())
        else:
            self.fail("应当抛出 TransitError")

    def test_network_error_hides_key(self):
        client = transit.TransitClient(FAKE_KEY)
        err = requests.ConnectionError(f"failed: /v4/stops?api-key={FAKE_KEY}")
        with mock.patch.object(client._session, "get", side_effect=err):
            self.assert_no_leak(lambda: client.get("stops.json"))

    def test_http_error_hides_key(self):
        client = transit.TransitClient(FAKE_KEY)
        resp = mock.Mock(status_code=500, text=f"bad {FAKE_KEY}")
        with mock.patch.object(client._session, "get", return_value=resp):
            self.assert_no_leak(lambda: client.get("stops.json"))

    def test_malformed_config_hides_key(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.json"
            path.write_text(f'{{"api_key": "{FAKE_KEY}"')
            self.assert_no_leak(lambda: transit.load_api_key(path))


class ParsingTest(unittest.TestCase):
    def test_coords(self):
        self.assertEqual(transit.parse_coords("49.895,-97.138"), (49.895, -97.138))
        self.assertEqual(transit.parse_coords("49.895 -97.138"), (49.895, -97.138))
        self.assertIsNone(transit.parse_coords("414 osborne"))
        self.assertIsNone(transit.parse_coords("12345"))

    def test_time(self):
        self.assertEqual(transit.time_arg("8:05"), "08:05:00")
        self.assertEqual(transit.time_arg("2026-12-15T23:00"), "2026-12-15T23:00:00")
        with self.assertRaises(argparse.ArgumentTypeError):
            transit.time_arg("25:00")

    def test_departures_sorted_and_string_booleans(self):
        def stop(cancelled, kind, scheduled, estimated=None):
            t = {"scheduled": scheduled}
            if estimated:
                t["estimated"] = estimated
            return {"cancelled": cancelled, "times": {kind: t}, "bus": {"key": 1}}

        rows = transit.collect_departures({"route-schedules": [
            {"route": {"number": "A"}, "scheduled-stops": [
                stop("false", "departure", "2026-12-15T16:00:00", "2026-12-15T16:10:00")]},
            {"route": {"number": "B"}, "scheduled-stops": [
                stop("true", "arrival", "2026-12-15T16:05:00")]},
        ]})
        self.assertEqual([r["route"]["number"] for r in rows], ["B", "A"])
        self.assertEqual([r["cancelled"] for r in rows], [True, False])
        self.assertEqual(transit.status_text(rows[1]).plain, "晚 10 分")
        self.assertEqual(transit.status_text({**rows[1], "bus": {}}).plain, "按时刻表")

    def test_time_warning(self):
        times = {"start": "2026-12-16T07:51:00", "end": "2026-12-16T08:08:00"}
        day = "2026-12-16"
        self.assertIn("08:00", transit.time_warning(times, day, "08:00", None))
        self.assertIsNone(transit.time_warning(times, day, "07:51", None))
        self.assertIn("08:00", transit.time_warning(times, day, None, "08:00"))
        self.assertIsNone(transit.time_warning(times, day, None, "08:08"))

    def test_wait(self):
        now = datetime(2026, 12, 15, 16, 0)
        self.assertEqual(transit.wait_text(datetime(2026, 12, 15, 17, 5), now), "1 时 5 分")
        self.assertEqual(transit.wait_text(datetime(2026, 12, 15, 15, 59), now), "已过")


if __name__ == "__main__":
    unittest.main()
