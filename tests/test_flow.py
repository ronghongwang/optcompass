"""盤中力道推估測試：python3 -m unittest tests.test_flow"""
import datetime as dt
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import analytics as A
import server

T = A.wall(dt.date(2026, 12, 21), 9, 0)


class Flow(unittest.TestCase):
    def test_sign(self):
        st = {}
        self.assertEqual([A.minute_sign(st, "a", p) for p in (10, 11, 11, 9, 9, 10)], [0, 1, 1, -1, -1, 1])

    def test_minutes_match_snapshot_view(self):
        """逐筆回補的結果，等於每分鐘末只看到最後價與累計量的即時採集。"""
        ticks = [(T, 10, 4), (T, 12, 2), (T + 60, 11, 6), (T + 180, 11, 2), (T + 240, 13, 8)]
        got = A.flow_minutes([(ts, "X", 100, "C", px, v) for ts, px, v in ticks])
        self.assertEqual([(a[0] - T, a[4], a[6]) for a in got], [(0, 3, 0), (60, 3, -1), (180, 1, -1), (240, 4, 1)])
        self.assertEqual(got[0][5], 10 * 2 + 12 * 1)

    def test_resets_between_sessions(self):
        self.assertNotEqual(A.session_key(T), A.session_key(T + 7 * 3600))
        got = A.flow_minutes([(T, "X", 1, "C", 10, 2), (T + 7 * 3600, "X", 1, "C", 20, 2)])
        self.assertEqual([a[6] for a in got], [0, 0])


class FrontMonth(unittest.TestCase):
    def test_rolls_at_night_session_of_settlement_day(self):
        for when, want in (((2026, 12, 15, 15, 0), "202612"), ((2026, 12, 16, 0, 0), "202612"), ((2026, 12, 16, 13, 29), "202612"),
                           ((2026, 12, 16, 15, 0), "202701"), ((2026, 12, 31, 23, 0), "202701"), ((2026, 11, 2, 9, 0), "202611")):
            self.assertEqual(server.front_month(server.wall_ts(dt.datetime(*when))), want, when)

    def test_one_contract_per_session(self):
        base = server.wall_ts(dt.datetime(2026, 12, 16))
        rows = [dict(contract_date=c, volume=v, t=base + h * 3600) for h in (1, 9, 16) for c, v in (("202612", 1), ("202701", 9), ("202612/202701", 99))]
        got = [(ts - base, r["contract_date"]) for ts, r in server.near_rows(rows, lambda r: r["t"])]
        self.assertEqual(sorted(got), [(3600, "202612"), (32400, "202612"), (57600, "202612")])     # 還有成交就還沒結算
        rows = [r for r in rows if not (r["contract_date"] == "202612" and r["t"] > base + 50000)]
        got = [(ts - base, r["contract_date"]) for ts, r in server.near_rows(rows, lambda r: r["t"])]
        self.assertEqual(sorted(got), [(3600, "202612"), (32400, "202612"), (57600, "202701")])

    def test_closing_auction_joins_previous_bar(self):
        t = server.wall_ts(dt.datetime(2026, 12, 21, 13, 44))
        bars = [[t, 10, 11, 9, 10, 1], [t + 60, 12, 12, 12, 12, 1]]
        for tf in (5, 60):
            self.assertEqual([b[1:] for b in server._agg(bars, tf)], [[10, 12, 9, 12]])


if __name__ == "__main__":
    unittest.main()
