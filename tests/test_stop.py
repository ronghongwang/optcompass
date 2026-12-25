"""停損健檢與籌碼地形圖：python3 -m unittest tests.test_stop"""
import json
import os
import shutil
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import analytics as A
import server
import space as S


class Wash(unittest.TestCase):
    def test_shape_and_validation(self):
        e, w = S.estimate(1140, 38000, .3, .012), S.model()["wash"]
        v = [S.wash(e, d) for d in range(10, 3000, 20)]
        self.assertTrue(all(0 <= b <= a <= 1 for a, b in zip(v, v[1:])))      # 停損越遠，被掃後走回來的比例越低
        self.assertLess(w["error"], .03)
        self.assertTrue(all(abs(p - h) < .05 for p, h in w["test"]))

    @unittest.skipUnless(shutil.which("node"), "沒有 node")
    def test_frontend(self):
        e = S.estimate(1140, 38000, .3, .012)
        js = f"""global.window={{}};global.localStorage={{getItem:()=>null,setItem(){{}}}};
const E={json.dumps(e)};global.S={{space:{{est:E,model:{{wash:{json.dumps(S.model()['wash'])}}}}}}};global.spaceOk=()=>E;global.touchP=(p,F)=>E.top*Math.exp(-Math.pow(Math.abs(p-F)/E.scale/E.lam,E.k));
eval(require('fs').readFileSync({json.dumps(os.path.join(ROOT, 'web', 'stop.js'))},'utf8'));const c=(o,F)=>window.Stop.calc({{side:1,prod:'TX',qty:1,entry:null,stop:null,budget:null,...o}},F);
console.log(JSON.stringify([c({{}},38000),c({{stop:37800,qty:2,budget:50000}},38000),c({{side:-1,prod:'MTX',entry:38100,stop:38050}},38000),c({{side:-1,stop:37900}},38000),c({{prod:'TMF',entry:38050,stop:37950}},38000)]))"""
        none, long, lock, wrong, micro = json.loads(subprocess.run(["node", "-e", js], capture_output=True, check=True, text=True).stdout)
        self.assertIsNone(none)
        self.assertEqual((long["pts"], long["money"], long["lots"]), (-200, -80000, 1))   # 大台每點 200 元；上限 5 萬只夠 1 口
        self.assertAlmostEqual(long["p"], S.touch(e, 200), places=9)
        self.assertAlmostEqual(long["back"], S.wash(e, 200), places=9)
        self.assertAlmostEqual(long["gap"], S.wash(e, 200, "gap"), places=9)
        self.assertEqual((lock["pts"], lock["money"], lock["hit"], lock["lots"]), (50, 2500, False, None))  # 停損已移到獲利區
        self.assertTrue(wrong["hit"])
        self.assertIsNone(wrong["p"])
        self.assertEqual(micro["money"], -1000)


class Terrain(unittest.TestCase):
    def setUp(self):
        A.srv = server
        self.oi = {"2026-12-22": {"202612W4": {(1000, "C"): 900}, "202701": {(1000, "C"): 100, (900, "P"): 50}},
                   "2026-12-23": {"202612W4": {(1000, "C"): 800}, "202701": {(1000, "C"): 160, (900, "P"): 300, (2000, "C"): 9}},
                   "2026-12-24": {"202701": {(1000, "C"): 100}, "202612F4": {(1000, "C"): 70}}}
        self.fut = {"2026-12-22": 1000, "2026-12-23": 1000, "2026-12-24": 990}

    def test_expired_contracts_are_not_counted_as_closing(self):
        r = A.terrain_calc(self.oi, self.fut)
        d = {x["date"]: x["k"] for x in r["days"]}
        self.assertEqual(d["2026-12-22"], [[900, 0, 0, 50, 0], [1000, 1000, 0, 0, 0]])     # 第一天沒有前一日，增減記 0
        self.assertEqual(d["2026-12-23"], [[900, 0, 0, 300, 250], [1000, 160, 60, 0, 0]])  # 202612W4 當天結算，不算減少 900 口；2000 太遠不列
        self.assertEqual(d["2026-12-24"], [[900, 0, 0, 0, -300], [1000, 170, 10, 0, 0]])   # 全部平倉也看得到；新掛牌合約算增加
        self.assertEqual(r["move"][1]["p_dn"], [[900, -300]])

    def test_single_contract(self):
        r = A.terrain_calc(self.oi, self.fut, "202612F4")
        self.assertEqual([(x["date"], x["k"]) for x in r["days"]], [("2026-12-24", [[1000, 70, 70, 0, 0]])])


if __name__ == "__main__":
    unittest.main()
