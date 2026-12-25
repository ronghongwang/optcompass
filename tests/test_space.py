"""今日空間：時刻換算、機率的基本性質、前後端公式一致：python3 -m unittest tests.test_space"""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import analytics as A
import server
import space as S

T = dt.datetime.fromisoformat


class Clock(unittest.TestCase):
    def test_clock(self):
        for t, n, m in (("2026-12-23 16:00", "2026-12-24", 60), ("2026-12-24 02:00", "2026-12-24", 660), ("2026-12-24 07:00", "2026-12-24", 1065),
                        ("2026-12-24 09:00", "2026-12-24", 1080), ("2026-12-24 14:00", "2026-12-28", 0), ("2026-12-24 20:00", "2026-12-28", 300),
                        ("2026-12-25 12:00", "2026-12-28", 1065), ("2026-12-27 12:00", "2026-12-28", 1065)):
            got = S.clock(T(t))
            self.assertEqual((str(got[0]), got[1]), (n, m), t)


class Model(unittest.TestCase):
    def test_probability_shape(self):
        prev = None
        for m in (0, 60, 500, 840, 1065, 1066, 1200, 1350, 1360, 1364):
            e = S.estimate(m, 38000, .3, .01)
            p = [S.touch(e, d) for d in range(0, 3000, 50)]
            self.assertTrue(all(0 <= b <= a <= 1 for a, b in zip(p, p[1:])), m)
            self.assertLess(e["low"], e["mid"])
            self.assertLess(e["mid"], e["high"])
            if m >= 1065 and prev:
                self.assertLess(e["mid"], prev * 1.02, m)         # 日盤越接近收盤，剩餘空間越小
            prev = e["mid"]
        self.assertGreater(S.touch(S.estimate(1200, 38000, .4, .01), 300), S.touch(S.estimate(1200, 38000, .2, .01), 300))

    def test_validation_is_good_enough(self):
        m = S.model()
        self.assertGreaterEqual(m["test_days"], 500)
        self.assertLess(m["error"], .02)
        self.assertTrue(all(abs(p - h) < .05 for p, h, n in m["calibration"] if n > 500))

    def test_implied_vol(self):
        F, k, v = 38000, 38500, .3 * (7 / 365) ** .5
        import math
        d1 = math.log(F / k) / v + v / 2
        px = F * S._cdf(d1) - k * S._cdf(d1 - v)
        self.assertAlmostEqual(S.implied_vol(F, k, True, px, 7), .3, places=3)

    @unittest.skipUnless(shutil.which("node"), "沒有 node")
    def test_frontend_formula_matches(self):
        with open(os.path.join(ROOT, "web", "app.js"), encoding="utf-8") as f:
            src = f.read()
        e = S.estimate(1140, 38000, .3, .012)
        fns = "\n".join(re.search(rf"^function {n}\(.*?(?:^}}|}}$)", src, re.S | re.M)[0] for n in ("touchP", "touchDist"))
        js = f"const spaceOk=()=>({json.dumps(e)});{fns}\nconsole.log(JSON.stringify([touchP(38200,38000),touchP(37500,38000),touchP(38000+touchDist(.3),38000),touchDist(.999)]))"
        got = json.loads(subprocess.run(["node", "-e", js], capture_output=True, check=True, text=True).stdout)
        for g, w in zip(got, (S.touch(e, 200), S.touch(e, 500), .3)):
            self.assertAlmostEqual(g, w, places=9)
        self.assertIsNone(got[3])


class Inputs(unittest.TestCase):
    """2026-12-25 休市：日盤收 38,306，夜盤最後成交 37,988，分 K 只到 12-24 13:44。"""
    w = staticmethod(lambda s: server.wall_ts(T(s)))

    def run_at(self, t, tick=None, night=None):
        ks = range(36000, 40001, 100)
        px = lambda k, c: max(1.5, 400 - abs(k - 38306) * .2)
        eod = {"asof": "2026-12-24", "fut": [{"date": "2026-12-23", "c": 37391}, {"date": "2026-12-24", "c": 38306}], "night": night,
               "contracts": [{"code": "202612W5", "strikes": [[k, 9, 0, 9, px(k, 1), 9, 0, 9, px(k, 0)] for k in ks]}]}
        bars = [[self.w("2026-12-24 13:44"), 38300, 38310, 38290, 38306, 5]]
        return server.space_inputs(eod, bars, tick, T(t))

    def test_uses_latest_trade_and_night_range(self):
        tick = {"t": self.w("2026-12-25 04:59:53"), "last": 37988, "high": 38746, "low": 37901}
        x = self.run_at("2026-12-25 12:00", tick)
        self.assertEqual((x["F"], x["hi"], x["lo"], x["tdate"], x["gap"], x["iv_old"]), (37988, 38746, 37901, "2026-12-28", 4, False))
        y = self.run_at("2026-12-25 12:00", None, {"date": "2026-12-28", "h": 38746, "l": 37901, "c": 37988})
        self.assertEqual((y["F"], y["hi"], y["lo"]), (37988, 38746, 37901))

    def test_before_night_opens(self):
        x = self.run_at("2026-12-24 14:30", {"t": self.w("2026-12-24 13:44:59"), "last": 38306, "high": 38471, "low": 37777})
        self.assertEqual((x["F"], x["hi"], x["m"]), (38306, None, 0))        # 日盤高低點不算進下一個交易日


class Walls(unittest.TestCase):
    def test_walls_stay_on_their_side(self):
        """Call 未平倉最大在現價下方時，不可以拿來當 Call 集中區。"""
        rows = [("202701", k, cp, oi, 1, 5) for k, c, p in ((900, 9000, 50), (950, 100, 700), (1000, 300, 9000), (1050, 800, 100)) for cp, oi in (("C", c), ("P", p))]
        A.srv = server
        r = A.calc_levels("2026-12-24", 980, rows, [])[0]
        self.assertEqual((r[6], r[9]), (1050, 950))


if __name__ == "__main__":
    unittest.main()
