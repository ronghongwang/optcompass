"""交易日曆與結算日順延：python3 -m unittest tests.test_market"""
import datetime as dt
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import market as M

T = dt.datetime.fromisoformat


class Calendar(unittest.TestCase):
    def test_expiry_rolls_over_holidays(self):
        # 左邊是合約，右邊是期交所實際的最後結算日
        for code, want in (("202612", "2026-12-16"), ("202612W4", "2026-12-23"), ("202301", "2023-01-30"), ("202402W1", "2024-02-15"),
                           ("202407W4", "2024-07-26"), ("202501W5", "2025-02-03"), ("202602", "2026-02-23"), ("202604F1", "2026-04-07"),
                           ("202609F4", "2026-09-29"), ("202610F4", "2026-10-27"), ("202612F4", "2026-12-28"), ("202701F1", "2027-01-04")):
            self.assertEqual(str(M.expiry(code)), want, code)

    def test_sessions_around_holiday(self):
        for t, want in (("2026-12-24 13:44", "day"), ("2026-12-24 14:00", None), ("2026-12-24 15:00", "night"), ("2026-12-25 04:59", "night"),
                        ("2026-12-25 05:00", None), ("2026-12-25 10:00", None), ("2026-12-25 20:00", None), ("2026-12-26 01:00", None),
                        ("2026-12-28 02:00", None), ("2026-12-28 08:45", "day")):
            self.assertEqual(M.session(T(t)), want, t)
        self.assertEqual([M.last_session(T(t)) for t in ("2026-12-24 14:00", "2026-12-25 10:00", "2026-12-26 10:00")], ["day", "night", "night"])
        self.assertEqual(M.next_start(T("2026-12-25 10:00")), T("2026-12-28 08:45"))
        self.assertEqual(M.next_start(T("2026-12-24 14:00")), T("2026-12-24 15:00"))

    def test_trade_date(self):
        for t, want in (("2026-12-24 14:29", "2026-12-24"), ("2026-12-24 15:00", "2026-12-28"), ("2026-12-25 03:00", "2026-12-28"), ("2026-12-23 16:00", "2026-12-24")):
            self.assertEqual(str(M.trade_date(T(t))), want, t)

    def test_update_keeps_builtin_when_source_is_incomplete(self):
        old = set(M.closed)
        try:
            self.assertFalse(M.update(["2026-12-24"]))
            days = [dt.date(2027, 1, 4) + M.DAY * i for i in range(300)]
            days = [str(d) for d in days if M.is_open(d)]
            self.assertFalse(M.update(days[:100] + days[160:]))      # 中間缺一大段
            self.assertEqual(M.closed, old)
            self.assertTrue(M.update([d for d in days if d != "2027-07-14"]))
            self.assertEqual(M.closed - old, {dt.date(2027, 7, 14)})
        finally:
            M.closed = old


if __name__ == "__main__":
    unittest.main()
