"""盤中力道推估測試：python3 -m unittest tests.test_flow"""
import datetime as dt
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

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


class Strike(unittest.TestCase):
    """履約價明細：先回傳手邊有的日子，再從最近的日子一次補一天。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.calls, self.fail = [], False

        def finmind(ds, _id, start):
            self.assertEqual(ds, "TaiwanOptionTick")
            self.calls.append(start)
            if self.fail:
                raise RuntimeError("離線")
            return [{"date": f"{start} 09:00:00", "contract_date": "202612F4", "ExercisePrice": 100, "PutCall": "Call", "price": 5, "volume": 4}]
        db = sqlite3.connect(":memory:")
        db.executescript(A.SCHEMA)
        db.execute("insert into oi values ('2026-12-23','202612F4',100,'C',7,8,5.5)")
        for p in (mock.patch.object(server, "FLOW_DIR", tmp.name), mock.patch.object(server, "finmind", finmind), mock.patch.object(A, "_db", db),
                  mock.patch.object(server, "opt_symbols", lambda c: {}), mock.patch.dict(os.environ, FINMIND_TOKEN="x"),
                  mock.patch.dict(server._flow_mem, clear=True), mock.patch.dict(server._live_cache, clear=True),
                  mock.patch.object(server, "now_tpe", lambda: dt.datetime(2026, 12, 25, 15, 0, tzinfo=server.TPE))):
            p.start()
            self.addCleanup(p.stop)

    def test_partial_then_fill(self):
        r = server.build_strike("202612F4", 100)
        self.assertEqual((r["pending"], r["bars"]["C"], self.calls), (5, [], []))       # 12/20 是週日
        self.assertEqual(r["oi"]["C"], [["2026-12-23", 7, 8, 5.5]])
        got = [server.build_strike("202612F4", 100, True) for _ in range(5)]
        self.assertEqual([x["pending"] for x in got], [4, 3, 2, 1, 0])
        self.assertEqual(self.calls, [f"2026-12-{d}" for d in (25, 24, 23, 22, 21)])
        self.assertEqual(len(got[-1]["bars"]["C"]), 5)
        server.build_strike("202612F4", 100, True)
        self.assertEqual(len(self.calls), 5)

    def test_failed_download_is_not_saved_as_empty(self):
        self.fail, d = True, dt.date(2026, 12, 21)
        self.assertEqual(server.flow_day(d, "202612F4", "100C"), [])
        self.assertFalse(os.path.exists(os.path.join(server.FLOW_DIR, str(d), "_done")))
        self.fail = False
        server._flow_mem.clear()
        self.assertEqual(len(server.flow_day(d, "202612F4", "100C")), 1)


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
