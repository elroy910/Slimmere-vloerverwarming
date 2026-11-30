import os
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import heating
from heating_status import HeatingHealth


def report(mode_dp="2", target_dp="16", mode="MANUAL", target=230):
    return {"dps": {mode_dp: mode, target_dp: target, "104": 0, "107": False}}


class ScheduleTests(unittest.TestCase):
    def test_four_daily_boundaries(self):
        schedule = heating.Schedule(260, 160)
        for hour, minute, expected in (
            (0, 0, 160), (5, 59, 160), (6, 0, 260), (7, 29, 260),
            (7, 30, 160), (18, 59, 160), (19, 0, 260), (21, 59, 260),
            (22, 0, 160), (23, 59, 160),
        ):
            with self.subTest(hour=hour, minute=minute):
                local_time = datetime(2026, 11, 30, hour, minute)
                self.assertEqual(schedule.target_at(local_time), expected)

    def test_berlin_switches_on_local_time_in_both_seasons(self):
        schedule = heating.Schedule(260, 160)
        berlin = ZoneInfo(heating.TIME_ZONE)
        for month, start_hour_utc in ((1, 5), (7, 4)):
            with self.subTest(month=month):
                before = datetime(2026, month, 1, start_hour_utc - 1, 59, tzinfo=timezone.utc)
                start = datetime(2026, month, 1, start_hour_utc, tzinfo=timezone.utc)
                self.assertEqual(schedule.target_at(before.astimezone(berlin)), 160)
                self.assertEqual(schedule.target_at(start.astimezone(berlin)), 260)

    def test_poll_is_aligned_to_schedule_boundaries(self):
        for seconds, expected in ((0, 30), (11, 19), (30, 30), (59, 1)):
            with self.subTest(seconds=seconds):
                now = datetime(2026, 11, 30, 18, 59, seconds, tzinfo=timezone.utc)
                self.assertEqual(heating.seconds_until_poll(now), expected)

    def test_configuration_requires_two_valid_ordered_temperatures(self):
        for settings in (
            {},
            {"COMFORT_C": "26.5"},
            {"COMFORT_C": "26.1", "LOW_C": "16"},
            {"COMFORT_C": "41", "LOW_C": "16"},
            {"COMFORT_C": "NaN", "LOW_C": "16"},
            {"COMFORT_C": "26.5", "LOW_C": "26.5"},
        ):
            with self.subTest(settings=settings), patch.dict(os.environ, settings, clear=True):
                with self.assertRaises(ValueError):
                    heating.Schedule.from_env()
        with patch.dict(os.environ, {"COMFORT_C": "26.5", "LOW_C": "16"}, clear=True):
            self.assertEqual(heating.Schedule.from_env(), heating.Schedule(265, 160))


class ThermostatTests(unittest.TestCase):
    def setUp(self):
        self.device = Mock()
        self.schedule = heating.Schedule(260, 160)
        self.time = datetime(2026, 11, 30, 19, 15)

    def test_both_profiles_set_only_the_target_at_start_in_a_window(self):
        for mode_dp, target_dp in heating.MRC_PROFILES:
            with self.subTest(mode_dp=mode_dp, target_dp=target_dp):
                self.device.reset_mock()
                self.device.status.side_effect = [
                    report(mode_dp, target_dp), report(mode_dp, target_dp, target=260),
                ]
                self.assertEqual(heating.reconcile(self.device, self.schedule, lambda: self.time), (260, True))
                self.device.set_value.assert_called_once_with(target_dp, 260)
                self.assertEqual(self.device.status.call_count, 2)

    def test_already_correct_target_needs_no_write(self):
        self.device.status.return_value = report(target=260)
        self.assertEqual(heating.reconcile(self.device, self.schedule, lambda: self.time), (260, False))
        self.device.set_value.assert_not_called()

    def test_scheduler_records_health_after_completed_checks(self):
        for response, expected, target in (
            (report(target=260), "healthy", 260),
            (report(mode="AUTO", target=220), "unhealthy", 220),
            ({"Err": "905"}, "unhealthy", None),
        ):
            with self.subTest(expected=expected), patch.object(heating.time, "sleep", side_effect=KeyboardInterrupt):
                self.device.status.return_value = response
                health = HeatingHealth()
                with self.assertRaises(KeyboardInterrupt):
                    heating.run_controller(self.device, self.schedule, lambda: self.time, health)
                self.assertEqual(health.snapshot(), (expected, self.time, target))

    def test_missing_setpoint_reports_the_field_and_waits_for_a_reading(self):
        incomplete = {"dps": {
            "2": "MANUAL", "3": "warming", "24": 175, "102": "1", "104": 0, "107": False,
        }}
        self.device.status.side_effect = [incomplete, report(), report(target=260)]
        with self.assertRaisesRegex(heating.ThermostatError, r"doeltemperatuur ontbreekt \(DP 16\)"):
            heating.reconcile(self.device, self.schedule, lambda: self.time)
        self.device.set_value.assert_not_called()

        self.assertEqual(heating.reconcile(self.device, self.schedule, lambda: self.time), (260, True))
        self.device.set_value.assert_called_once_with("16", 260)

    def test_recovery_after_missing_2200_applies_low_temperature(self):
        self.device.status.side_effect = [
            {"Error": "network", "Err": "905"}, report(target=260), report(target=160),
        ]
        with self.assertRaises(heating.ThermostatError):
            heating.reconcile(self.device, self.schedule, lambda: self.time)
        self.device.set_value.assert_not_called()

        self.time = datetime(2026, 11, 30, 22, 5)
        self.assertEqual(heating.reconcile(self.device, self.schedule, lambda: self.time), (160, True))
        self.device.set_value.assert_called_once_with("16", 160)

    def test_clock_is_checked_after_status_read(self):
        def delayed_status():
            self.time = datetime(2026, 11, 30, 22, 0)
            return report(target=160)

        self.time = datetime(2026, 11, 30, 21, 59, 59)
        self.device.status.side_effect = delayed_status
        self.assertEqual(heating.reconcile(self.device, self.schedule, lambda: self.time), (160, False))
        self.device.set_value.assert_not_called()

    def test_unconfirmed_write_raises(self):
        self.device.status.return_value = report()
        with self.assertRaisesRegex(heating.ThermostatError, "niet bevestigd"):
            heating.reconcile(self.device, self.schedule, lambda: self.time)
        self.device.set_value.assert_called_once_with("16", 260)

    def test_missing_acknowledgement_is_verified_by_fresh_status(self):
        self.device.set_value.return_value = None
        self.device.status.side_effect = [report(), report(target=260)]
        self.assertEqual(heating.reconcile(self.device, self.schedule, lambda: self.time), (260, True))

    def test_paused_or_unrecognized_status_never_writes(self):
        for dps in (
            {"2": "AUTO"}, {"2": "HOLIDAY"}, {"2": "SLOW"},
            {"2": "OTHER"}, {"16": True}, {"103": "MANUAL", "102": 230},
            {"107": True}, {"107": None}, {"107": 0},
            {"104": 1}, {"104": 2}, {"104": 3}, {"104": None},
        ):
            with self.subTest(dps=dps):
                status = report()
                status["dps"].update(dps)
                self.device.status.return_value = status
                with self.assertRaises(heating.ThermostatError):
                    heating.reconcile(self.device, self.schedule, lambda: self.time)
        self.device.set_value.assert_not_called()

    def test_check_reports_target_and_never_writes(self):
        self.device.status.return_value = report(target=225)
        with patch.object(heating, "connect_thermostat", return_value=self.device):
            with patch("builtins.print") as output:
                self.assertEqual(heating.main(["check"]), 0)
        output.assert_called_once_with("MRC-profiel DP 2/16, modus MANUAL, doeltemperatuur 22.5 °C.")
        self.device.status.assert_called_once_with()
        self.device.set_value.assert_not_called()


if __name__ == "__main__":
    unittest.main()
