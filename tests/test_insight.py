"""預測力成績單的純計算測試：python3 -m unittest tests.test_insight"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import analytics as A


def lv(date, F, pw, cw, pain, code="202601", front=1, month=1, sd=100, sum_c=10, sum_p=20):
    return dict(date=date, code=code, expiry="2026-01-21", front=front, month=month, F=F, cw=cw, pw=pw,
                pain=pain, sd=sd, sum_c=sum_c, sum_p=sum_p)


class Scorecard(unittest.TestCase):
    def setUp(self):
        closes = [100, 110, 90, 130, 120]
        self.fut = {f"2026-01-0{i + 1}": (c, c + 5, c - 5, c) for i, c in enumerate(closes)}
        self.lv = [lv("2026-01-01", 100, 80, 120, 105), lv("2026-01-02", 110, 100, 120, 100),
                   lv("2026-01-03", 90, 80, 120, 100), lv("2026-01-04", 130, 100, 140, 120)]
        self.ff = {"2026-01-01": 0, "2026-01-02": 50, "2026-01-03": -20, "2026-01-04": 30, "2026-01-05": 10}
        self.out = A.scorecard_calc(self.fut, self.lv, {"202601": 104}, self.ff,
                                    [dict(kind="cw", result="held"), dict(kind="pw", result="untested"),
                                     dict(kind="pw", result="broken"), dict(kind="cw", result="na"),
                                     dict(kind="pain", result="toward")])
        self.m = {m["key"]: m for m in self.out["metrics"]}

    def test_range_next(self):
        # 110 在 80~120 內；90 不在 100~120；130 不在 80~120；120 在 100~140
        self.assertEqual((self.m["range_next"]["n"], self.m["range_next"]["hit"]), (4, 2))
        self.assertEqual([d.get("hit") for d in self.out["days"]], [True, False, False, True, None])

    def test_settle(self):
        self.assertEqual((self.m["range_settle"]["n"], self.m["range_settle"]["hit"]), (4, 4))
        self.assertEqual((self.m["sd_cover"]["n"], self.m["sd_cover"]["hit"]), (4, 4))
        # 痛點比當時價格更接近結算價 104：105 對 100 ✓、100 對 110 ✓、100 對 90 ✓、120 對 130 ✓
        self.assertEqual(self.m["pain_settle"]["hit"], 4)

    def test_foreign_direction(self):
        # 外資調整 +50→隔日跌 ✗、-70→漲 ✗、+50→跌 ✗
        self.assertEqual((self.m["foreign"]["n"], self.m["foreign"]["hit"]), (3, 0))
        self.assertAlmostEqual(self.m["foreign"]["base"], 2 / 3, places=3)

    def test_walls(self):
        self.assertEqual((self.m["wall_far"]["n"], self.m["wall_far"]["hit"]), (3, 1))
        self.assertEqual((self.m["wall_hold"]["n"], self.m["wall_hold"]["hit"], self.m["wall_hold"]["broken"]), (2, 1, 1))

    def test_grade(self):
        self.assertEqual(A.grade(0.9, 0.5, 5), "few")
        self.assertEqual(A.grade(0.6, 0.5, 50), "good")
        self.assertEqual(A.grade(0.52, 0.5, 50), "coin")
        self.assertEqual(A.grade(0.3, 0.5, 50), "bad")
        self.assertEqual(A.grade(0.62, 0.683, 50, calib=True), "good")
        self.assertEqual(A.grade(0.4, 0.683, 50, calib=True), "off")


if __name__ == "__main__":
    unittest.main()
