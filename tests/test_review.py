"""前向紀錄稽核與檢討測試：python3 -m unittest tests.test_review"""
import json
import os
import sqlite3
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import analytics as A
import playbook as P
import review
import server
import tracker

DATES = [f"2026-12-{d:02d}" for d in (1, 2, 3, 4, 7, 8, 9, 10, 11, 14, 15, 16, 17, 18)]
trade = lambda pct, live=True, **k: dict({"kind": "edge", "side": 1, "points": pct * 100, "pct": pct, "ctl": 0.0, "live": live}, **k)


def session(d, n, px=1000):
    """d 盤後的完整交易日：16:00～05:00 與 n 的 08:45～13:45，每分鐘一根。"""
    e = A.D(d)
    t = [A.wall(e, 16) + i * 60 for i in range(780)] + [A.wall(A.D(n), 8, 45) + i * 60 for i in range(300)]
    return [[x, px, px, px, px, 1] for x in t]


class Recorder(unittest.TestCase):
    """用小型資料庫跑完整流程：即時判斷、當機、整天沒開。"""

    def setUp(self):
        tracker.srv = A.srv = server
        self.db, self.lock = sqlite3.connect(":memory:"), threading.RLock()
        self.db.executescript(A.SCHEMA)
        for d in DATES:
            self.db.execute("insert into fut values (?,1000,1010,990,1000,1)", (d,))
        for d in DATES[9:12]:
            self.db.execute("insert into levels(date,code,expiry,front,F,cw,pw,sd) values (?,'X','2026-12-30',1,1000,1050,950,0)", (d,))
        self.bars = session("2026-12-14", "2026-12-15") + session("2026-12-15", "2026-12-16") + session("2026-12-16", "2026-12-17")
        self.tr = self.make()

    def make(self):
        return tracker.Tracker(self.db, self.lock, lambda m: None, lambda: False)

    def play(self, d, skip=()):
        ends = sorted({b[0] + 300 for b in server._agg([b for b in self.bars if A.wall(A.D(d), 16) <= b[0] < A.wall(A.D(d), 37, 45)], 5)})
        for e in ends:
            if e not in skip:
                self.tr.step([b for b in self.bars if b[0] < e + 10], e + 10)

    def day(self, d):
        return next(x for x in review.build(self.tr.q, self.tr.info, None)["days"] if x["date"] == d)

    def test_full_day_is_complete(self):
        self.play("2026-12-14")
        r = self.day("2026-12-14")
        self.assertEqual((r["expect"], r["bars"], r["ontime"], r["diff"], r["complete"], r["open"]), (216, 216, 216, [], True, False))

    def test_outage(self):
        t0 = A.wall(A.D("2026-12-14"), 20)
        self.play("2026-12-14", {t0})                       # 漏一輪，5 分鐘後補上仍算即時
        self.assertTrue(self.day("2026-12-14")["complete"])
        self.play("2026-12-15", {A.wall(A.D("2026-12-15"), 20) + i * 300 for i in range(6)})
        r = self.day("2026-12-15")
        self.assertEqual((r["ontime"], r["complete"]), (211, False))      # 停 30 分鐘：最早的 5 根超過 10 分鐘

    def test_missed_day_is_backfilled_as_incomplete(self):
        self.play("2026-12-14")
        self.tr = self.make()                               # 12/15 整天沒開，12/16 才又啟動
        self.play("2026-12-16")
        now = self.bars[-1][0] + 600
        self.assertEqual(self.tr.close_missed(self.bars, now), 1)
        self.assertEqual(self.tr.close_missed(self.bars, now), 0)
        out = review.build(self.tr.q, self.tr.info, None)
        self.assertEqual([(d["date"], d["complete"]) for d in out["days"]],
                         [("2026-12-14", True), ("2026-12-15", False), ("2026-12-16", True)])
        self.assertEqual((out["streak"], out["best"]), (1, 1))
        self.assertEqual(self.day("2026-12-15")["ontime"], 0)

    def test_open_day_not_counted(self):
        self.tr.step([b for b in self.bars if b[0] < A.wall(A.D("2026-12-14"), 17)], A.wall(A.D("2026-12-14"), 17, 0) + 10)
        out = review.build(self.tr.q, self.tr.info, None)
        self.assertEqual((out["days"][0]["open"], out["days"][0]["bars"], out["streak"]), (True, 12, 0))

    def test_changed_record_is_reported(self):
        self.play("2026-12-14")
        self.db.execute("insert into playbook_log values ('2026-12-14','edge',1,'trigger','TRIGGERED',1,1,1,1,null,null,1,0,'x')")
        self.tr.step(self.bars[:1080], self.bars[1079][0] + 400)
        self.assertEqual(self.day("2026-12-14")["diff"], ["區間邊緣做多觸發：盤中有、重算沒有"])


class Stats(unittest.TestCase):
    def test_expected_and_gap(self):
        self.assertEqual((review.expected(False), review.expected(True)), (216, 213))
        r = lambda bars, ok: review.complete({"expect": 216, "bars": bars, "ontime": ok})
        self.assertEqual([r(216, 216), r(210, 210), r(209, 209), r(216, 215)], [True, True, False, False])

    def test_streak(self):
        d = lambda s: [{"complete": c == "1"} for c in s]
        self.assertEqual(review.streak(d("110111")), (3, 3))
        self.assertEqual(review.streak(d("1110")), (0, 3))
        self.assertEqual(review.streak([]), (0, 0))

    def test_side_by_side(self):
        bt = {"rules": P.RULES_VERSION, "trades": [trade(x) for x in (-0.1, 0.1) * 50]}
        row = lambda f, b=bt: next(r for r in review.side_by_side(f, b) if r["name"] == "區間邊緣做多")
        self.assertEqual((row([])["verdict"], row([])["bt_n"], row([])["bt_pct"]), ("none", 100, 0))
        self.assertEqual(row([trade(0.1)] * 5)["verdict"], "few")
        self.assertEqual(row([trade(0.1), trade(-0.1)] * 20)["verdict"], "same")
        self.assertEqual(row([trade(-0.1)] * 40)["verdict"], "below")
        self.assertEqual(row([trade(0.1)] * 40)["verdict"], "above")
        self.assertEqual(row([trade(0.1)] * 40, dict(bt, rules="舊版"))["verdict"], "nobt")

    def test_only_live_trades_count(self):
        q = sqlite3.connect(":memory:")
        q.executescript(review.SCHEMA + tracker.notify.SCHEMA)
        q.execute("insert into playbook_day values ('2026-12-14','2026-12-15','X',216,216,216,'[]',?,?,1)",
                  (json.dumps([trade(0.1), trade(0.5, False)]), P.RULES_VERSION))
        out = review.build(lambda s, a=(): q.execute(s, a).fetchall(), None, None)
        self.assertEqual((out["rows"][-1]["n"], out["rows"][-1]["pct"]), (1, 0.1))

    def test_control_matches_backtest_formula(self):
        b5 = [[i * 300, 100, 101, 99, 100] for i in range(20)]
        t = {"side": 1, "entry": 100, "level": 90, "target": 120, "entry_ts": 86400 * 3 + 600}
        self.assertAlmostEqual(review.control(t, [b5, b5]), P.exit_path(b5, 2, 1, .1, .2))
        self.assertIsNone(review.control(t, []))


if __name__ == "__main__":
    unittest.main()
