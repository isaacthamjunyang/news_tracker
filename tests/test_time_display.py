import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from bot.time_display import (
    format_date_day_month_year,
    format_date_range_short,
)


class DateFormatTests(unittest.TestCase):
    def test_day_no_leading_zero(self):
        dt = datetime(2026, 12, 4, 12, 0, tzinfo=ZoneInfo("UTC"))
        self.assertEqual(format_date_day_month_year(dt), "4 Dec 2026")

    def test_range_same_month(self):
        start = datetime(2026, 12, 1, tzinfo=ZoneInfo("UTC"))
        end = datetime(2026, 12, 4, tzinfo=ZoneInfo("UTC"))
        self.assertEqual(format_date_range_short(start, end), "1 - 4 Dec 2026")

    def test_range_cross_month(self):
        start = datetime(2026, 11, 28, tzinfo=ZoneInfo("UTC"))
        end = datetime(2026, 12, 3, tzinfo=ZoneInfo("UTC"))
        self.assertEqual(
            format_date_range_short(start, end), "28 Nov - 3 Dec 2026"
        )


if __name__ == "__main__":
    unittest.main()