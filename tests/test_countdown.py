"""K 棒收盤倒數（web/app.js 的 barLeft、fmtLeft）；需要 node，沒有就略過。"""
import calendar
import json
import os
import re
import shutil
import subprocess
import time
import unittest

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "app.js")


def ts(s):
    return calendar.timegm(time.strptime(s, "%Y-%m-%d %H:%M:%S"))


@unittest.skipUnless(shutil.which("node"), "沒有 node")
class Countdown(unittest.TestCase):
    def run_js(self, expr):
        with open(APP, encoding="utf-8") as f:
            src = f.read()
        fns = "\n".join(re.search(rf"^function {n}\(.*?^}}", src, re.S | re.M)[0] for n in ("barLeft", "fmtLeft"))
        return json.loads(subprocess.run(["node", "-e", f"{fns}\nconsole.log(JSON.stringify({expr}))"],
                                         capture_output=True, check=True, text=True).stdout)

    def test_left(self):
        cases = [  # 2026-12-21 是週一
            ("2026-12-21 08:45:00", 5, 300), ("2026-12-21 09:44:59", 60, 1), ("2026-12-21 09:45:00", 60, 3600),
            ("2026-12-21 13:44:30", 15, 30), ("2026-12-21 13:45:00", 5, None), ("2026-12-21 14:59:59", 5, None),
            ("2026-12-21 15:00:00", 60, 3600), ("2026-12-21 23:59:50", 1, 10), ("2026-12-22 04:59:00", 60, 60),
            ("2026-12-22 05:00:00", 1, None), ("2026-12-21 02:00:00", 5, None), ("2026-12-26 02:00:00", 5, 300),
            ("2026-12-26 09:00:00", 5, None), ("2026-12-27 16:00:00", 5, None),
            ("2026-12-21 13:00:00", "D", 2700), ("2026-12-21 20:00:00", "D", None),
        ]
        got = self.run_js(f"{json.dumps([[ts(t), tf] for t, tf, _ in cases])}.map(a => barLeft(...a))")
        for (t, tf, want), g in zip(cases, got):
            self.assertEqual(g, want, (t, tf))

    def test_format(self):
        self.assertEqual(self.run_js("[0, 9.2, 299, 3600, 17999].map(fmtLeft)"),
                         ["00:00", "00:10", "04:59", "1:00:00", "4:59:59"])


if __name__ == "__main__":
    unittest.main()
