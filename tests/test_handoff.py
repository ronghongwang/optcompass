"""盤前交接卡與證據標籤：python3 -m unittest tests.test_handoff"""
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
import server
import space

T = dt.datetime.fromisoformat
w = lambda s: server.wall_ts(T(s))


class Handoff(unittest.TestCase):
    """2026-12-24 晚上開始、屬於 12-28 的夜盤；12-25 休市。"""
    def calc(self, t, bars=(), tick=None, night=None, inst=(), fut=None):
        px = lambda k: max(1.5, 400 - abs(k - 38306) * .2)
        con = lambda code, exp: {"code": code, "expiry": exp, "strikes": [[k, 9, 0, 9, px(k), 9, 0, 9, px(k)] for k in range(36000, 40001, 100)]}
        eod = {"asof": "2026-12-24", "night": night, "fut": fut or [{"date": "2026-12-23", "c": 37391}, {"date": "2026-12-24", "c": 38306}],
               "contracts": [con("202612F4", "2026-12-28"), con("202612W5", "2026-12-30"), con("202701", "2027-01-20")]}
        day = [[w("2026-12-24 13:44"), 38300, 38310, 38290, 38306, 5]]
        return server.handoff_calc(eod, day + list(bars), tick, list(inst), None, T(t))

    def test_finished_night_from_official_row(self):
        r = self.calc("2026-12-28 08:00", night={"date": "2026-12-28", "o": 38190, "h": 38746, "l": 37901, "c": 37988, "v": 1})
        n = r["night"]
        self.assertEqual((n["c"] - n["base"], n["h"] - n["l"], n["done"], n["rolled"]), (-318, 845, True, False))
        self.assertTrue(5 <= n["pct"] <= 95)
        self.assertEqual((r["tdate"], r["expiring"], r["next"]["code"], r["gap"]), ("2026-12-28", ["202612F4"], "202612W5", 4))

    def test_running_night_uses_newest_price(self):
        bars = [[w("2026-12-24 15:00"), 38190, 38200, 38100, 38150, 9], [w("2026-12-24 20:00"), 38150, 38400, 38120, 38380, 9]]
        n = self.calc("2026-12-24 20:05", bars, {"t": w("2026-12-24 20:04"), "last": 38420, "high": 38430, "low": 38090, "open": 38190})["night"]
        self.assertEqual((n["o"], n["h"], n["l"], n["c"], n["done"], n["pct"]), (38190, 38430, 38090, 38420, False, None))

    def test_day_prices_never_leak_into_night(self):
        self.assertIsNone(self.calc("2026-12-24 14:30", tick={"t": w("2026-12-24 13:44"), "last": 38306, "high": 38471, "low": 37777})["night"])
        bars = [[w("2026-12-24 15:00"), 38190, 38200, 38100, 38150, 9], [w("2026-12-28 09:00"), 39000, 39900, 36000, 39000, 9]]
        n = self.calc("2026-12-28 09:01", bars, {"t": w("2026-12-28 09:01"), "last": 39000, "high": 39900, "low": 36000})["night"]
        self.assertEqual((n["h"], n["l"], n["c"]), (38200, 38100, 38150))

    def test_after_monthly_settlement_compares_with_night_open(self):
        eod = {"night": None, "fut": [{"date": "2026-12-16", "c": 40000}]}
        n = server.night_summary(eod, [[w("2026-12-16 15:00"), 40200, 40250, 40180, 40230, 5]], None, dt.date(2026, 12, 17), T("2026-12-16 15:00"))
        self.assertEqual((n["base"], n["rolled"]), (40200, True))

    def test_institution_rank(self):
        inst = [{"date": f"d{i:02}", "foreign": i * 10, "dealer": 0, "trust": 0} for i in range(1, 31)] + [{"date": "2026-12-28", "foreign": -205, "dealer": 3, "trust": 0}]
        i = self.calc("2026-12-28 08:00", inst=inst)["inst"]
        self.assertEqual((i["date"], i["foreign"], i["rank"], i["days"]), ("2026-12-28", -205, round(20 / 30, 2), 30))
        self.assertIsNone(self.calc("2026-12-28 08:00")["inst"])


@unittest.skipUnless(shutil.which("node"), "沒有 node")
class Evidence(unittest.TestCase):
    def test_every_tag_has_a_complete_record(self):
        web, used = os.path.join(ROOT, "web"), set()
        for f in os.listdir(web):
            if f.endswith((".js", ".html")):
                src = open(os.path.join(web, f), encoding="utf-8").read()
                used |= set(re.findall(r"Ev\.tag\('(\w+)'", src)) | set(re.findall(r'data-evs="(\w+)', src))
                if f == "handoff.js":
                    used |= set(re.findall(r", '(night|fnight|space)'\)", src))
        js = f"""global.window={{}};global.document={{addEventListener(){{}}}};global.fmt=(n,d)=>Number(n).toFixed(d||0);global.S={{space:{{model:{json.dumps(space.model())}}}}};
eval(require('fs').readFileSync({json.dumps(os.path.join(web, 'evidence.js'))},'utf8'));const o={{}};for(const k in window.Ev.DB)o[k]=[window.Ev.DB[k].k,window.Ev.html(k)];console.log(JSON.stringify(o))"""
        db = json.loads(subprocess.run(["node", "-e", js], capture_output=True, check=True, text=True).stdout)
        self.assertGreaterEqual(len(used), 10)
        self.assertEqual(used - set(db), set())
        for k, (kind, html) in db.items():
            self.assertIn(kind, ("ok", "no", "wait"), k)
            self.assertNotRegex(html, r"undefined|NaN|載入中|>—<", k)


if __name__ == "__main__":
    unittest.main()
