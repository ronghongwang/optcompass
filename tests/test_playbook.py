"""劇本引擎測試：python3 -m unittest tests.test_playbook"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import playbook as P

LV = dict(F=1000, cw=1050, pw=950, cw2=1100, pw2=900, sd=80, tt=1, tb=2)
UP = dict(marketState="TREND_UP", rangeHigh=980, rangeLow=900)
DN = dict(marketState="TREND_DOWN", rangeHigh=1100, rangeLow=1020)
RG = dict(marketState="RANGE", rangeHigh=1050, rangeLow=950)


def feed(s, rows, q, flow=None):
    for i, r in enumerate(rows):
        s.on_bar((i * 300, *r), q, flow)
    s.finish(len(rows) * 300, rows[-1][3])
    return s.result()


def flat(c):
    return (c, c, c, c)


class Playbook(unittest.TestCase):
    def test_breakout_enters_next_open_and_hits_target(self):
        s = P.Setup("breakout", 1, LV)
        r = feed(s, [flat(1045), (1045, 1056, 1045, 1055), (1057, 1060, 1056, 1060), (1060, 1085, 1060, 1082)], UP, 5)
        self.assertEqual((r["trigger_ts"], r["entry_ts"], r["entry"]), (600, 600, 1057))
        self.assertEqual((r["outcome"], r["exit"], r["confirm"]), ("TARGET", 1080, True))  # +1σ=1080 比次牆 1100 近
        self.assertAlmostEqual(r["points"], 23 - P.cost(1057))

    def test_direction_filter(self):
        rows = [flat(1045), flat(1055), flat(1056)]
        for q in (RG, DN, None):
            self.assertIsNone(feed(P.Setup("breakout", 1, LV), rows, q))
        self.assertIsNotNone(feed(P.Setup("breakout", 1, LV, use_qfr=False), rows, None))

    def test_stop_exits_next_open(self):
        r = feed(P.Setup("breakout", 1, LV), [flat(1045), flat(1055), flat(1055), flat(1049), flat(1040), flat(1090)], UP)
        self.assertEqual((r["outcome"], r["exit"], r["exit_ts"]), ("STOPPED", 1040, 1200))

    def test_short_mirrors_long(self):
        long = [(1045, 1046, 1044, 1045), (1045, 1056, 1045, 1055), (1057, 1060, 1056, 1060), (1060, 1085, 1060, 1082)]
        short = [(2000 - o, 2000 - l, 2000 - h, 2000 - c) for o, h, l, c in long]
        a, b = feed(P.Setup("breakout", 1, LV), long, UP), feed(P.Setup("breakout", -1, LV), short, DN)
        self.assertEqual((a["outcome"], a["exit"] - a["entry"]), (b["outcome"], b["entry"] - b["exit"]))

    def test_pullback_uses_wall_or_range_edge(self):
        r = feed(P.Setup("pullback", 1, LV), [flat(990), (990, 990, 980, 985), flat(986)], UP)
        self.assertEqual((r["level"], r["target"]), (980, 1050))

    def test_edge_and_fakeout_are_exclusive(self):
        touch = [flat(960), (960, 960, 950, 955), flat(956), flat(957)]
        broke = [flat(960), flat(945), flat(953), flat(954)]
        self.assertIsNotNone(feed(P.Setup("edge", 1, LV), touch, RG))
        self.assertIsNone(feed(P.Setup("fakeout", 1, LV), touch, RG))
        self.assertIsNone(feed(P.Setup("edge", 1, LV), broke, RG))
        self.assertEqual(feed(P.Setup("fakeout", 1, LV), broke, RG)["target"], 1000)

    def test_trigger_on_last_bar_is_not_a_trade(self):
        self.assertIsNone(feed(P.Setup("breakout", 1, LV), [flat(1045), flat(1055)], UP))

    def test_fires_once_and_no_lookahead(self):
        rows = [flat(1045), flat(1055), flat(1055), flat(1049), flat(1040), flat(1055), flat(1090)]
        full = feed(P.Setup("breakout", 1, LV), rows, UP)
        self.assertEqual(full["exit"], 1040)
        self.assertEqual(full, feed(P.Setup("breakout", 1, LV), rows[:5] + [flat(1)], UP))

    def test_next_wall(self):
        self.assertEqual(P.next_wall({1050: 9, 1060: 5, 1070: 7, 1200: 99}, 1050, 1000, 1), 1070)
        self.assertIsNone(P.next_wall({1050: 9}, 1050, 1000, 1))

    def test_control_path_same_exit_rules(self):
        bars = [(i * 300, *flat(p)) for i, p in enumerate((100, 98, 97, 120))]
        self.assertAlmostEqual(P.exit_path(bars, 0, 1, .01, None), (97 - 100 - P.cost(100)) / 100 * 100)


if __name__ == "__main__":
    unittest.main()
