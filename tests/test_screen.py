"""Multi-monitor placement: popups stay on the monitor they were opened from."""
import datetime as dt
import time
import unittest
from unittest import mock

from subusage import core, screen
from subusage.core import UsageWindow, fmt_clock, pace_pct


class FakeTk:
    def __init__(self, w=1920, h=1080):
        self.w, self.h = w, h

    def winfo_screenwidth(self):
        return self.w

    def winfo_screenheight(self):
        return self.h


class GuessTests(unittest.TestCase):
    def test_primary_and_neighbours(self):
        self.assertEqual(screen.guess(1920, 1080, 100, 100), (0, 0, 1920, 1080))
        self.assertEqual(screen.guess(1920, 1080, 100, -500), (0, -1080, 1920, 0))      # monitor above
        self.assertEqual(screen.guess(1920, 1080, 100, 1500), (0, 1080, 1920, 2160))    # monitor below
        self.assertEqual(screen.guess(1920, 1080, -10, 300), (-1920, 0, 0, 1080))       # monitor to the left


class PlacementTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(screen, "IS_WIN", False)
        p.start()
        self.addCleanup(p.stop)

    def test_tooltip_stays_on_upper_monitor(self):
        # The widget sits on a monitor above the primary one (negative y). The old code clamped y to 0,
        # which put the popup at the top of the primary monitor below.
        tk = FakeTk()
        x, y = 1700, -300
        area = screen.work_area(tk, x, y)
        px, py = screen.near_pointer(area, x, y, 260, 180)
        self.assertLess(py, 0)
        self.assertGreaterEqual(py, -1080)
        self.assertLessEqual(py + 180, 0)
        self.assertLessEqual(px + 260, 1920)            # flipped left of the pointer, still on screen

    def test_tooltip_bottom_edge_moves_up(self):
        area = (0, 0, 1920, 1080)
        _px, py = screen.near_pointer(area, 500, 1060, 260, 180)
        self.assertLessEqual(py + 180, 1080)

    def test_beside_prefers_left_then_right(self):
        area = (-1920, 0, 0, 1080)
        self.assertEqual(screen.beside(area, -400, 50, 300, 500, 300), (-912, 50))
        x, _y = screen.beside(area, -1900, 50, 300, 500, 300)          # no room on the left
        self.assertEqual(x, -1900 + 300 + 12)

    def test_windows_uses_monitor_api(self):
        with mock.patch.object(screen, "IS_WIN", True), \
                mock.patch.object(screen, "_win_monitor", return_value=(0, -1440, 2560, -40)):
            self.assertEqual(screen.work_area(FakeTk(), 10, -100), (0, -1440, 2560, -40))
            self.assertTrue(screen.on_screen(FakeTk(), 10, -100))
        with mock.patch.object(screen, "IS_WIN", True), mock.patch.object(screen, "_win_monitor", return_value=None):
            self.assertFalse(screen.on_screen(FakeTk(), 10, -100))      # that monitor was unplugged
            self.assertEqual(screen.work_area(FakeTk(), 10, 100), (0, 0, 1920, 1080))


class PaceAndClockTests(unittest.TestCase):
    def test_pace_pct(self):
        now = time.time()
        self.assertAlmostEqual(pace_pct(UsageWindow("w", 10, now + 3600, 4 * 3600), now), 75)
        self.assertIsNone(pace_pct(UsageWindow("w", 10, now + 3600, None), now))
        self.assertIsNone(pace_pct(UsageWindow("w", 10, None, 3600), now))

    def test_fmt_clock(self):
        now = dt.datetime(2026, 12, 15, 9, 0).timestamp()
        self.assertEqual(fmt_clock(dt.datetime(2026, 12, 15, 15, 40).timestamp(), now), "3:40 PM")
        self.assertEqual(fmt_clock(dt.datetime(2026, 12, 17, 9, 5).timestamp(), now), "Thu 9:05 AM")
        self.assertEqual(fmt_clock(dt.datetime(2026, 12, 28, 9, 5).timestamp(), now), "Dec 28")


if __name__ == "__main__":
    unittest.main()
