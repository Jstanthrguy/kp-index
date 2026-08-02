from __future__ import annotations

import unittest
from datetime import datetime, timezone

from space_weather_monitor.util import (
    in_quiet_hours,
    kp_class,
    kp_color_hex,
    kp_to_g_level,
    parse_noaa_datetime,
    parse_noaa_message_datetime,
)


class UtilTests(unittest.TestCase):
    def test_parse_naive_noaa_time_as_utc(self):
        value = parse_noaa_datetime("2026-08-02 17:12:44.913")
        self.assertEqual(value.tzinfo, timezone.utc)

    def test_parse_noaa_message_time(self):
        value = parse_noaa_message_datetime("2026 Aug 02 1745 UTC")
        self.assertEqual(value, datetime(2026, 8, 2, 17, 45, tzinfo=timezone.utc))

    def test_kp_class_third_steps(self):
        self.assertEqual(kp_class(4.33), 4)
        self.assertEqual(kp_class(4.67), 5)
        self.assertEqual(kp_class(5.33), 5)
        self.assertEqual(kp_class(5.67), 6)

    def test_g_scale_uses_standard_kp_class(self):
        self.assertEqual(kp_to_g_level(4.33), (0, "Below G1"))
        self.assertEqual(kp_to_g_level(4.67), (1, "G1 Minor"))
        self.assertEqual(kp_to_g_level(5.67), (2, "G2 Moderate"))
        self.assertEqual(kp_to_g_level(9.0), (5, "G5 Extreme"))

    def test_kp_color_scale_boundaries(self):
        self.assertEqual(kp_color_hex(-1), "#7dd3fc")
        self.assertEqual(kp_color_hex(5), "#facc15")
        self.assertEqual(kp_color_hex(10), "#c084fc")

    def test_kp_color_scale_interpolates(self):
        self.assertEqual(kp_color_hex(4.5), "#ced925")
        self.assertNotEqual(kp_color_hex(5.25), kp_color_hex(5.75))

    def test_overnight_quiet_hours(self):
        late = datetime(2026, 8, 2, 23, 0)
        midday = datetime(2026, 8, 2, 12, 0)
        self.assertTrue(in_quiet_hours(late, "22:00", "07:00"))
        self.assertFalse(in_quiet_hours(midday, "22:00", "07:00"))


if __name__ == "__main__":
    unittest.main()
