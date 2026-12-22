"""盤中力道推估測試：python3 -m unittest tests.test_flow"""
import datetime as dt
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import analytics as A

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


if __name__ == "__main__":
    unittest.main()
