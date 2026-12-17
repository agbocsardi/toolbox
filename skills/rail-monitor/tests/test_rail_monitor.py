"""Offline regression tests for rail-monitor RT resolution, source attribution, and unknown guards."""

from __future__ import annotations

import argparse
import io
import json
import sys
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import rail  # noqa: E402
from rail_lib import iris, transitous  # noqa: E402
from rail_lib.models import TZ  # noqa: E402


class TestIrisParsing(unittest.TestCase):
    def test_delayed_departure_and_recovered_arrival_with_reason(self) -> None:
        plan_dep = ET.fromstring(
            """
            <timetable station="Border Bf" eva="8400999">
              <s id="trip-1-1">
                <tl c="RE" n="10001"/>
                <dp pt="3001150805" pp="1a" l="RE10" ppth="Mid Bf|Hub Hbf"/>
              </s>
            </timetable>
            """
        )
        fchg_dep = {
            "trip-1-1": ET.fromstring(
                """
                <s id="trip-1-1">
                  <dp ct="3001150815" l="RE10">
                    <m id="m1" t="d" c="48" ts="3001150735"/>
                  </dp>
                </s>
                """
            )
        }
        dep = iris.parse_stop_rt_from_xml(
            [plan_dep], fchg_dep, datetime(2030, 1, 15, 8, 5, tzinfo=TZ), "RE10 (10001)", is_arrival=False
        )
        self.assertIsNotNone(dep)
        assert dep is not None
        self.assertEqual(dep["delay_min"], 10)
        self.assertEqual(dep["source"], "db-iris")
        self.assertEqual(dep["platform"], "1a")
        self.assertFalse(dep["cancelled"])
        self.assertIn("Delay from previous journey (IRIS #48)", dep["reasons"])

        plan_arr = ET.fromstring(
            """
            <timetable station="Hub Hbf" eva="8000999">
              <s id="trip-1-10">
                <tl c="RE" n="10001"/>
                <ar pt="3001150909" pp="7" l="RE10" ppth="Border Bf|Mid Bf"/>
              </s>
            </timetable>
            """
        )
        fchg_arr = {
            "trip-1-10": ET.fromstring(
                """
                <s id="trip-1-10">
                  <ar ct="3001150909" cp="9" l="RE10">
                    <m id="m2" t="d" c="48" ts="3001150735"/>
                  </ar>
                </s>
                """
            )
        }
        arr = iris.parse_stop_rt_from_xml(
            [plan_arr], fchg_arr, datetime(2030, 1, 15, 9, 9, tzinfo=TZ), "RE10 (10001)", is_arrival=True
        )
        self.assertIsNotNone(arr)
        assert arr is not None
        self.assertEqual(arr["delay_min"], 0)
        self.assertEqual(arr["platform"], "9")
        self.assertTrue(arr["platform_changed"])

    def test_missing_fchg_or_ct_never_fabricates_on_time(self) -> None:
        plan = ET.fromstring(
            """
            <timetable station="Hub Hbf" eva="8000999">
              <s id="trip-2-1">
                <tl c="ICE" n="500"/>
                <dp pt="3001151022" pp="16"/>
              </s>
            </timetable>
            """
        )
        # Empty fchg
        self.assertIsNone(
            iris.parse_stop_rt_from_xml([plan], {}, datetime(2030, 1, 15, 10, 22, tzinfo=TZ), "ICE 500")
        )
        # fchg entry with message only, no ct and not cancelled
        fchg_no_ct = {"trip-2-1": ET.fromstring('<s id="trip-2-1"><dp><m id="m1" t="h" c="70"/></dp></s>')}
        self.assertIsNone(
            iris.parse_stop_rt_from_xml([plan], fchg_no_ct, datetime(2030, 1, 15, 10, 22, tzinfo=TZ), "ICE 500")
        )

    def test_cancellation_without_ct_is_detected(self) -> None:
        plan = ET.fromstring(
            """
            <timetable station="Hub Hbf" eva="8000999">
              <s id="trip-3-1">
                <tl c="ICE" n="822"/>
                <dp pt="3001150938" pp="18"/>
              </s>
            </timetable>
            """
        )
        fchg = {"trip-3-1": ET.fromstring('<s id="trip-3-1"><dp cs="c"/></s>')}
        res = iris.parse_stop_rt_from_xml([plan], fchg, datetime(2030, 1, 15, 9, 38, tzinfo=TZ), "ICE 822")
        self.assertIsNotNone(res)
        assert res is not None
        self.assertTrue(res["cancelled"])
        self.assertIsNone(res["rt"])


class TestTransitousGuards(unittest.TestCase):
    def test_utc_z_formatting(self) -> None:
        dt = datetime(2030, 1, 15, 8, 5, tzinfo=TZ)  # CET (+01:00)
        self.assertEqual(transitous._fmt_utc_z(dt), "2030-01-15T07:05:00Z")

    def test_rejects_no_rt_data_and_propagated_from_no_rt_origin(self) -> None:
        item_no_rt = {
            "realTime": True,
            "tripFrom": {"departureTimestampReason": "NO_RT_DATA"},
        }
        place_no_rt = {"departureTimestampReason": "NO_RT_DATA"}
        self.assertFalse(transitous._has_real_rt(item_no_rt, place_no_rt, is_arrival=False))

        # Arrival marked PROPAGATED while origin has NO_RT_DATA must NOT be trusted as live
        place_propagated = {"arrivalTimestampReason": "PROPAGATED"}
        self.assertFalse(transitous._has_real_rt(item_no_rt, place_propagated, is_arrival=True))

    def test_accepts_genuine_forecast_or_propagated_with_live_origin(self) -> None:
        item_live = {
            "realTime": True,
            "tripFrom": {"departureTimestampReason": "ACTUAL"},
        }
        self.assertTrue(transitous._has_real_rt(item_live, {"arrivalTimestampReason": "PROPAGATED"}, is_arrival=True))
        self.assertTrue(transitous._has_real_rt(item_live, {"departureTimestampReason": "FORECAST"}, is_arrival=False))


class TestWatchAttributionAndUnknownHandling(unittest.TestCase):
    def _sample_hafas_train(self) -> dict:
        return {
            "train": "RE10 (10001)",
            "date": "20300115",
            "jid": "mock-jid",
            "live": False,
            "cancelled": False,
            "alerts": [],
            "stops": [
                {
                    "station": "Border Station",
                    "extId": "8400999",
                    "arr_sched": None,
                    "arr_rt": None,
                    "arr_delay_min": None,
                    "dep_sched": "2030-01-15T08:05:00+01:00",
                    "dep_rt": None,
                    "dep_delay_min": None,
                    "platform": "1a",
                    "platform_sched": "1a",
                    "platform_changed": False,
                    "arr_cancelled": False,
                    "dep_cancelled": False,
                    "alerts": [],
                },
                {
                    "station": "Hub Hbf",
                    "extId": "8000999",
                    "arr_sched": "2030-01-15T09:09:00+01:00",
                    "arr_rt": None,
                    "arr_delay_min": None,
                    "dep_sched": "2030-01-15T09:11:00+01:00",
                    "dep_rt": None,
                    "dep_delay_min": None,
                    "platform": "7",
                    "platform_sched": "7",
                    "platform_changed": False,
                    "arr_cancelled": False,
                    "dep_cancelled": False,
                    "alerts": [],
                },
            ],
        }

    def _run_watch_json(self) -> tuple[int, dict]:
        args = argparse.Namespace(
            config=None,
            name="Test Trip",
            date="2030-01-15",
            leg=["10001:Border Station->Hub Hbf"],
            countries=None,
            state=None,
            only_changes=False,
            no_disruptions=True,
            no_rescue=True,
            json=True,
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = rail.cmd_watch(args)
        return code, json.loads(buf.getvalue())

    def test_watch_uses_db_iris_when_hafas_lacks_rt(self) -> None:
        dep_rt_dt = datetime(2030, 1, 15, 8, 15, tzinfo=TZ)
        arr_rt_dt = datetime(2030, 1, 15, 9, 9, tzinfo=TZ)

        def fake_iris(eva, sched_dt, train_name, is_arrival=False):
            if not is_arrival:
                return {
                    "rt": dep_rt_dt, "delay_min": 10, "platform": "1a", "platform_sched": "1a",
                    "platform_changed": False, "cancelled": False,
                    "reasons": ["Delay from previous journey (IRIS #48)"], "source": "db-iris",
                }
            return {
                "rt": arr_rt_dt, "delay_min": 0, "platform": "7", "platform_sched": "7",
                "platform_changed": False, "cancelled": False,
                "reasons": ["Delay from previous journey (IRIS #48)"], "source": "db-iris",
            }

        with (
            mock.patch.object(rail.hafas, "fetch_train", return_value=self._sample_hafas_train()),
            mock.patch.object(rail.iris, "lookup_stop_rt", side_effect=fake_iris),
            mock.patch.object(rail.transitous, "lookup_stop_rt", return_value=None),
            mock.patch.object(rail, "now_local", return_value=datetime(2030, 1, 15, 8, 4, tzinfo=TZ)),
        ):
            code, payload = self._run_watch_json()

        self.assertEqual(code, 2)  # WARN for +10m delay
        leg = payload["legs"][0]
        self.assertTrue(leg["live"])
        self.assertTrue(leg["dep_live"])
        self.assertTrue(leg["arr_live"])
        self.assertEqual(leg["dep_rt_source"], "db-iris")
        self.assertEqual(leg["arr_rt_source"], "db-iris")
        self.assertEqual(leg["dep_delay_min"], 10)
        self.assertEqual(leg["arr_delay_min"], 0)
        codes = [f["code"] for f in payload["findings"]]
        self.assertIn("DELAY", codes)
        self.assertNotIn("NO_LIVE_DATA", codes)
        self.assertNotIn("PARTIAL_LIVE_DATA", codes)

    def test_watch_discards_propagated_arrival_when_departure_unknown(self) -> None:
        arr_rt_dt = datetime(2030, 1, 15, 9, 9, tzinfo=TZ)

        def fake_transitous(station, sched_dt, train_name, is_arrival=False, dest_hint=None):
            if is_arrival:
                return {
                    "rt": arr_rt_dt, "delay_min": 0, "platform": "7", "platform_sched": "7",
                    "platform_changed": False, "cancelled": False,
                    "rt_reason": "PROPAGATED", "source": "transitous",
                }
            return None

        with (
            mock.patch.object(rail.hafas, "fetch_train", return_value=self._sample_hafas_train()),
            mock.patch.object(rail.iris, "lookup_stop_rt", return_value=None),
            mock.patch.object(rail.transitous, "lookup_stop_rt", side_effect=fake_transitous),
            mock.patch.object(rail, "now_local", return_value=datetime(2030, 1, 15, 8, 4, tzinfo=TZ)),
        ):
            code, payload = self._run_watch_json()

        self.assertEqual(code, 2)  # WARN NO_LIVE_DATA inside active window
        leg = payload["legs"][0]
        self.assertFalse(leg["live"])
        self.assertFalse(leg["dep_live"])
        self.assertFalse(leg["arr_live"])
        self.assertIsNone(leg["arr_rt"])
        self.assertIsNone(leg["arr_rt_source"])
        self.assertIn("NO_LIVE_DATA", [f["code"] for f in payload["findings"]])

    def test_watch_flags_partial_live_data_when_only_one_endpoint_live(self) -> None:
        arr_rt_dt = datetime(2030, 1, 15, 9, 9, tzinfo=TZ)

        def fake_iris(eva, sched_dt, train_name, is_arrival=False):
            if is_arrival:
                return {
                    "rt": arr_rt_dt, "delay_min": 0, "platform": "7", "platform_sched": "7",
                    "platform_changed": False, "cancelled": False,
                    "reasons": [], "source": "db-iris",
                }
            return None

        with (
            mock.patch.object(rail.hafas, "fetch_train", return_value=self._sample_hafas_train()),
            mock.patch.object(rail.iris, "lookup_stop_rt", side_effect=fake_iris),
            mock.patch.object(rail.transitous, "lookup_stop_rt", return_value=None),
            mock.patch.object(rail, "now_local", return_value=datetime(2030, 1, 15, 8, 4, tzinfo=TZ)),
        ):
            code, payload = self._run_watch_json()

        self.assertEqual(code, 2)
        leg = payload["legs"][0]
        self.assertFalse(leg["dep_live"])
        self.assertTrue(leg["arr_live"])
        self.assertIsNone(leg["dep_rt_source"])
        self.assertEqual(leg["arr_rt_source"], "db-iris")
        self.assertIn("PARTIAL_LIVE_DATA", [f["code"] for f in payload["findings"]])


if __name__ == "__main__":
    unittest.main()
