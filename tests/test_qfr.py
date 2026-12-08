"""QFR 引擎單元測試：python3 -m unittest discover tests"""
import math
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qfr
import qfr_golden

P = dict(qfr.DEFAULTS, corePeriod=5, signalPeriod=3)


def bar(i, c, o=None, h=None, l=None):
    o = c if o is None else o
    return (i * 60, o, max(o, c) if h is None else h, min(o, c) if l is None else l, c)


def wave(n=600, seed=7):
    rnd, px, out = random.Random(seed), 100.0, []
    for i in range(n):
        o = px
        px = max(5.0, px + math.sin(i / 23) * 0.9 + rnd.uniform(-1.2, 1.2))
        out.append((i * 60, o, max(o, px) + rnd.random(), min(o, px) - rnd.random(), px))
    return out


def rising_engine(levels=(None, None)):
    """一路上漲把引擎暖機成 BULL，再直接指定前段高低，方便單獨測突破與市場狀態。"""
    eng = qfr.QFREngine(P)
    for i in range(20):
        s = eng.update(bar(i, 100 + i * 0.01))
    assert s["trendDirection"] == "BULL"
    eng.bull_high, eng.bear_low = levels
    return eng


def st(**kw):
    base = {"timestamp": 1000, "marketState": "RANGE", "trendDirection": "BULL", "breakoutState": "NONE",
            "barsSinceBreakout": None, "breakoutDistancePct": None, "pricePositionZone": "UNDER_LEVEL_1"}
    base.update(kw)
    return base


class Params(unittest.TestCase):
    def test_levels_must_ascend(self):
        with self.assertRaises(ValueError):
            qfr.validate(dict(qfr.DEFAULTS, positionLevel1Pct=20, positionLevel2Pct=10))
        with self.assertRaises(ValueError):
            qfr.validate(dict(qfr.DEFAULTS, positionLevel1Pct=0))

    def test_config_file_loads(self):
        p = qfr.load_params("5", symbol="TXF", market="TAIFEX")
        self.assertEqual((p["corePeriod"], p["signalPeriod"]), (60, 10))


class Position(unittest.TestCase):
    def test_boundaries(self):
        want = {9.999: "UNDER_LEVEL_1", 10.0: "LEVEL_1_TO_2", 19.999: "LEVEL_1_TO_2", 20.0: "LEVEL_2_TO_3",
                29.999: "LEVEL_2_TO_3", 30.0: "OVER_LEVEL_3"}
        for d, zone in want.items():
            self.assertEqual(qfr.classify_position(d, qfr.DEFAULTS), (zone, "ABOVE"))
            self.assertEqual(qfr.classify_position(-d, qfr.DEFAULTS), (zone, "BELOW"))

    def test_custom_levels(self):
        p = dict(qfr.DEFAULTS, positionLevel1Pct=5, positionLevel2Pct=15, positionLevel3Pct=25)
        self.assertEqual(qfr.classify_position(5, p)[0], "LEVEL_1_TO_2")
        self.assertEqual(qfr.classify_position(25, p)[0], "OVER_LEVEL_3")


class MarketState(unittest.TestCase):
    def test_states(self):
        self.assertEqual(qfr.market_state(105, 110, 100), "RANGE")
        self.assertEqual(qfr.market_state(110, 110, 100), "RANGE")
        self.assertEqual(qfr.market_state(100, 110, 100), "RANGE")
        self.assertEqual(qfr.market_state(110.1, 110, 100), "TREND_UP")
        self.assertEqual(qfr.market_state(99.9, 110, 100), "TREND_DOWN")
        self.assertEqual(qfr.market_state(105, None, 100), "UNKNOWN")
        self.assertEqual(qfr.market_state(105, 110, None), "UNKNOWN")

    def test_range_width_and_distance(self):
        eng = rising_engine((110, 100))
        s = eng.update(bar(20, 105))
        self.assertAlmostEqual(s["rangeWidthPct"], 10.0)
        self.assertIsNone(s["distanceFromRangePct"])
        s = eng.update(bar(21, 121))
        self.assertAlmostEqual(s["distanceFromRangePct"], 10.0)
        eng = rising_engine((110, 100))
        eng.update(bar(20, 105))
        s = eng.update(bar(21, 95))
        self.assertEqual(s["marketState"], "TREND_DOWN")
        self.assertAlmostEqual(s["distanceFromRangePct"], 5.0)


class Warmup(unittest.TestCase):
    def test_unknown_until_initialised(self):
        eng = qfr.QFREngine(P)
        for i in range(P["corePeriod"] + P["signalPeriod"] - 1):
            s = eng.update(bar(i, 100 + i))
            self.assertIsNone(s["trendDirection"])
            self.assertEqual(s["marketState"], "UNKNOWN")
        self.assertEqual(eng.update(bar(99, 200))["trendDirection"], "BULL")


class Structure(unittest.TestCase):
    def test_turns_store_previous_segment_levels(self):
        states, _ = qfr.run(wave(), P, "T", "1")
        candles = wave()
        seg_start, turns = None, 0
        for i, s in enumerate(states):
            if s["trendDirection"] is None:
                continue
            if seg_start is None:
                seg_start = i
            if s["turn"] == "NONE":
                continue
            turns += 1
            seg = candles[seg_start:i]
            if s["turn"] == "TURN_BEAR":      # BULL → BEAR：保存剛結束多方段的最高價
                self.assertEqual(states[i - 1]["trendDirection"], "BULL")
                self.assertEqual(s["rangeHigh"], max(c[2] for c in seg))
            else:                              # BEAR → BULL：保存剛結束空方段的最低價
                self.assertEqual(states[i - 1]["trendDirection"], "BEAR")
                self.assertEqual(s["rangeLow"], min(c[3] for c in seg))
            seg_start = i
        self.assertGreater(turns, 6)


class Breakout(unittest.TestCase):
    def test_up_anchor_and_return(self):
        eng = rising_engine((110, 100))
        s = eng.update(bar(20, 109))
        self.assertEqual(s["breakoutState"], "NONE")
        s = eng.update(bar(21, 111))                       # 突破 K
        self.assertEqual((s["breakoutState"], s["barsSinceBreakout"], s["breakoutLevel"]), ("UP", 0, 110))
        self.assertEqual(s["breakoutEvent"], "UP")
        self.assertIsNone(s["breakoutDistancePct"])       # 下一根還沒出現
        s = eng.update(bar(22, 114, o=112))               # 起算價＝突破後下一根開盤
        self.assertEqual((s["barsSinceBreakout"], s["breakoutEvent"]), (1, "NONE"))
        self.assertAlmostEqual(s["breakoutDistancePct"], (114 - 112) / 112 * 100)
        s = eng.update(bar(23, 117.6))
        self.assertEqual(s["barsSinceBreakout"], 2)
        self.assertAlmostEqual(s["breakoutDistancePct"], 5.0)
        s = eng.update(bar(24, 110))                       # 收回區間 → 未突破
        self.assertEqual((s["breakoutState"], s["barsSinceBreakout"], s["breakoutDistancePct"]), ("NONE", None, None))

    def test_down_distance_is_positive(self):
        eng = rising_engine((110, 100))
        eng.update(bar(20, 101))
        s = eng.update(bar(21, 99))
        self.assertEqual((s["breakoutState"], s["breakoutLevel"]), ("DOWN", 100))
        s = eng.update(bar(22, 95, o=98))
        self.assertAlmostEqual(s["breakoutDistancePct"], (98 - 95) / 98 * 100)
        self.assertAlmostEqual(s["rawBreakoutReturnPct"], (95 - 98) / 98 * 100)
        s = eng.update(bar(23, 100))
        self.assertEqual(s["breakoutState"], "NONE")

    def test_up_to_down_directly(self):
        eng = rising_engine((110, 100))
        eng.update(bar(20, 105))
        self.assertEqual(eng.update(bar(21, 111))["breakoutState"], "UP")
        eng.update(bar(22, 100))
        self.assertEqual(eng.update(bar(23, 99))["breakoutState"], "DOWN")

    def test_state_follows_market_state_without_cross(self):
        eng = rising_engine()
        eng.update(bar(20, 120))
        eng.bull_high, eng.bear_low = 110, 100            # 結構成形時收盤已在區間外：狀態是 UP，但沒有突破事件與錨點
        s = eng.update(bar(21, 121))
        self.assertEqual((s["marketState"], s["breakoutState"], s["breakoutEvent"]), ("TREND_UP", "UP", "NONE"))
        self.assertEqual((s["barsSinceBreakout"], s["breakoutDistancePct"]), (None, None))

    def test_rebreak_resets_anchor(self):
        eng = rising_engine((110, 100))
        eng.update(bar(20, 109))
        eng.update(bar(21, 111))
        eng.update(bar(22, 113, o=112))
        eng.update(bar(23, 108))                           # 回到區間：清空錨點
        s = eng.update(bar(24, 112))
        self.assertEqual((s["breakoutEvent"], s["barsSinceBreakout"], s["breakoutDistancePct"]), ("UP", 0, None))
        s = eng.update(bar(25, 115, o=114))
        self.assertAlmostEqual(s["breakoutDistancePct"], (115 - 114) / 114 * 100)


class Notifications(unittest.TestCase):
    def kinds(self, a, b, params=qfr.DEFAULTS):
        return [(e["eventType"], e["previousValue"], e["currentValue"]) for e in qfr.detect_events(a, b, "2330", "1D", params)]

    def test_market_state(self):
        for a, b in (("RANGE", "TREND_UP"), ("TREND_UP", "RANGE"), ("TREND_UP", "TREND_DOWN")):
            self.assertEqual(self.kinds(st(marketState=a), st(marketState=b)), [("MARKET_STATE_CHANGE", a, b)])

    def test_trend_direction(self):
        for a, b in (("BULL", "BEAR"), ("BEAR", "BULL")):
            self.assertEqual(self.kinds(st(trendDirection=a), st(trendDirection=b)), [("TREND_DIRECTION_CHANGE", a, b)])

    def test_breakout(self):
        for a, b in (("NONE", "UP"), ("UP", "NONE"), ("NONE", "DOWN"), ("DOWN", "NONE"), ("UP", "DOWN"), ("DOWN", "UP")):
            self.assertEqual(self.kinds(st(breakoutState=a), st(breakoutState=b)), [("BREAKOUT_STATE_CHANGE", a, b)])

    def test_extreme_zone_enter_only(self):
        hi, mid = st(pricePositionZone="OVER_LEVEL_3"), st(pricePositionZone="LEVEL_2_TO_3")
        self.assertEqual(self.kinds(mid, hi), [("EXTREME_POSITION_ENTER", "LEVEL_2_TO_3", "OVER_LEVEL_3")])
        self.assertEqual(self.kinds(hi, mid), [])
        self.assertEqual(self.kinds(hi, hi), [])
        self.assertEqual(self.kinds(st(pricePositionZone="UNDER_LEVEL_1"), st(pricePositionZone="LEVEL_1_TO_2")), [])
        on = dict(qfr.DEFAULTS, notifyWhenExitExtremeZone=True)
        self.assertEqual(self.kinds(hi, mid, on), [("EXTREME_POSITION_EXIT", "OVER_LEVEL_3", "LEVEL_2_TO_3")])

    def test_no_event_without_change_or_before_ready(self):
        self.assertEqual(self.kinds(st(), st()), [])
        self.assertEqual(self.kinds(None, st()), [])
        self.assertEqual(self.kinds(st(marketState="UNKNOWN"), st()), [])
        self.assertEqual(self.kinds(st(trendDirection=None), st()), [])

    def test_event_key_dedup(self):
        e = qfr.detect_events(st(), st(marketState="TREND_UP", timestamp=1788327000), "2330", "1D")[0]
        self.assertEqual(e["eventId"], "2330:1D:MARKET_STATE_CHANGE:TREND_UP:1788327000")
        _, events = qfr.run(wave(), P, "T", "1")
        ids = [e["eventId"] for e in events]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids, [e["eventId"] for e in qfr.run(wave(), P, "T", "1")[1]])


class Consistency(unittest.TestCase):
    def test_batch_equals_incremental(self):
        candles = wave()
        batch, _ = qfr.run(candles, P, "T", "1")
        eng = qfr.QFREngine(P)
        for c, b in zip(candles, batch):
            self.assertEqual(eng.update(c), b)
        seen = {s["marketState"] for s in batch} | {s["breakoutState"] for s in batch}
        self.assertTrue({"RANGE", "TREND_UP", "TREND_DOWN", "UP", "DOWN", "NONE"} <= seen)


class PublicPayload(unittest.TestCase):
    def test_no_private_values_leak(self):
        states, events = qfr.run(wave(), P, "T", "1")
        text = __import__("json").dumps(qfr.public(states, events, P, "T", "1")).lower()
        for word in ("core", "signal", "ama", "smoothing", "efficiency", "private", "raw"):
            self.assertNotIn(word, text)

    def test_shape(self):
        states, events = qfr.run(wave(), P, "T", "1")
        out = qfr.public(states, events, P, "T", "1")
        self.assertTrue(out["ready"])
        self.assertEqual(out["position_levels"], [10.0, 20.0, 30.0])
        for k in ("market_state", "trend_direction", "breakout_state", "range_width_pct", "distance_from_range_pct",
                  "bars_since_breakout", "breakout_distance_pct", "price_position_zone"):
            self.assertIn(k, out["state"])


class GoldenParity(unittest.TestCase):
    """與黃金參考實作（QFR選股工具/qfr_verify.py::compute_qfr）逐根對帳。"""
    FIELDS = {"trend_direction": "trendDirection", "market_state": "marketState", "breakout_state": "breakoutState",
              "previous_bull_high": "rangeHigh", "previous_bear_low": "rangeLow", "range_width_pct": "rangeWidthPct",
              "distance_from_range_pct": "distanceFromRangePct", "bars_since_breakout": "barsSinceBreakout",
              "breakout_distance_pct": "breakoutDistancePct", "price_position_zone": "pricePositionZone",
              "price_position_direction": "pricePositionDirection", "reverse_cross": "reverseCross"}

    def check(self, candles, **kw):
        p = dict(qfr.DEFAULTS, corePeriod=kw.get("core_period", 60), signalPeriod=kw.get("signal_period", 10),
                 positionLevel1Pct=kw.get("level1", 10.0), positionLevel2Pct=kw.get("level2", 20.0),
                 positionLevel3Pct=kw.get("level3", 30.0))
        rows = [{"date": c[0], "open": c[1], "high": c[2], "low": c[3], "close": c[4]} for c in candles]
        gold = qfr_golden.compute_qfr(rows, **kw)
        eng, seen = qfr.QFREngine(p), set()
        for t, c in enumerate(candles):
            s = eng.update(c)
            priv = eng.private_core()
            self.assertEqual(priv["coreValue"], gold["core_value"][t], f"core @{t}")
            self.assertEqual(priv["signalValue"], gold["signal_value"][t], f"signal @{t}")
            for g, mine in self.FIELDS.items():
                self.assertEqual(s[mine], gold[g][t], f"{g} @{t}")
            seen |= {s["marketState"], s["breakoutEvent"], s["pricePositionZone"], "RC" if s["reverseCross"] else None}
        return seen

    def test_default_parameters(self):
        seen = self.check(wave(1500, seed=3))
        self.assertTrue({"RANGE", "TREND_UP", "TREND_DOWN", "UP", "DOWN"} <= seen)

    def test_small_periods_cover_every_branch(self):
        seen = set()
        for seed in range(12):
            seen |= self.check(wave(900, seed=seed), core_period=10, signal_period=3, level1=0.5, level2=1.5, level3=3.0)
        self.assertTrue({"RANGE", "TREND_UP", "TREND_DOWN", "UP", "DOWN", "RC",
                         "UNDER_LEVEL_1", "LEVEL_1_TO_2", "LEVEL_2_TO_3", "OVER_LEVEL_3"} <= seen)

    def test_warmup_indices(self):
        eng = qfr.QFREngine(qfr.DEFAULTS)
        for t, c in enumerate(wave(80)):
            s = eng.update(c)
            priv = eng.private_core()
            self.assertEqual(priv["coreValue"] is not None, t >= 60)
            self.assertEqual(priv["signalValue"] is not None, t >= 69)
            self.assertEqual(s["trendDirection"] is not None, t >= 69)
            if t == 60:
                self.assertEqual(priv["coreValue"], c[4])       # 第一筆直接種入收盤價

    def test_flat_prices_are_bear_and_below(self):
        eng = qfr.QFREngine(P)
        for i in range(30):
            s = eng.update(bar(i, 100))
        self.assertEqual((s["trendDirection"], s["pricePositionDirection"]), ("BEAR", "BELOW"))


if __name__ == "__main__":
    unittest.main()
