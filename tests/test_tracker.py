"""盤中追蹤與提醒測試：python3 -m unittest tests.test_tracker"""
import json
import os
import sqlite3
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import analytics as A
import notify
import playbook as P
import server
import tracker

LV = dict(F=1000, cw=1050, pw=950, cw2=None, pw2=None, sd=0, tt=1, tb=2)
flat = lambda c: (c, c, c, c)


def watch(rows, q=None):
    w, out = P.Watch(LV), []
    for i, r in enumerate(rows):
        out += [(a["kind"], a["price"], a["up"], a["ts"]) for a in w.on_bar((i * 300, *r), q)]
    return out


class WatchTest(unittest.TestCase):
    def test_touch_cross_back_once_each(self):
        rows = [flat(1040), (1040, 1049, 1040, 1045), (1045, 1050, 1044, 1046), flat(1052), flat(1048), flat(1055), flat(1040)]
        self.assertEqual(watch(rows), [("touch", 1050, False, 600), ("cross", 1050, True, 1200), ("back", 1050, False, 1500)])

    def test_close_on_level_is_not_cross(self):
        self.assertEqual([a[0] for a in watch([flat(1040), flat(1050), flat(1051)])], ["touch", "cross"])

    def test_start_beyond_wall_is_not_cross(self):
        self.assertEqual(watch([flat(1060), flat(1061)]), [])

    def test_qfr_level_replaced(self):
        w = P.Watch(LV)
        for i, (c, hi) in enumerate(((1000, 1010), (1000, 1010), (1000, 1030), (1012, 1030))):
            out = w.on_bar((i * 300, *flat(c)), {"rangeHigh": hi, "rangeLow": None})
        self.assertEqual(out, [])            # 1010 已被 1030 取代
        self.assertFalse(w.items[1010]["active"])

    def test_same_price_merges_names(self):
        w = P.Watch(dict(LV, cw2=1050))
        self.assertEqual(w.items[1050]["names"], ["Call 集中區", "第二 Call 集中區"])


def mem():
    db, lock = sqlite3.connect(":memory:"), threading.RLock()
    db.executescript(notify.SCHEMA)

    def x(sql, args=()):
        n = db.execute(sql, args).rowcount
        db.commit()
        return n
    return db, lambda sql, args=(): db.execute(sql, args).fetchall(), x


class NotifyTest(unittest.TestCase):
    def make(self, effects, enabled=True):
        self.db, self.q, self.x = mem()
        self.sent = []

        def send(text):
            e = effects.pop(0) if effects else None
            self.sent.append(text)
            if e:
                raise e
        return notify.Notifier(self.q, self.x, send, lambda: enabled)

    def state(self):
        return [r[0] for r in self.q("select tg from notify_log order by id")]

    def test_duplicate_key_is_sent_once(self):
        n = self.make([])
        self.assertTrue(n.add("a", "d", 100, 105, "touch", 1, "A", "x"))
        self.assertFalse(n.add("a", "d", 400, 405, "touch", 1, "A", "x"))
        n.add("b", "d", 100, 105, "cross", 2, "B", "y")
        n.flush(110)
        n.flush(120)
        self.assertEqual((len(self.sent), self.state()), (1, ["sent", "sent"]))   # 同一根 K 合併成一則

    def test_late_is_logged_not_sent(self):
        n = self.make([])
        n.add("a", "d", 100, 100 + notify.LATE + 1, "touch", 1, "A", "x")
        n.flush(9999)
        self.assertEqual((self.sent, self.state()), ([], ["late"]))

    def test_retry_then_success(self):
        n = self.make([notify.Retry("x", 15)])
        n.add("a", "d", 100, 105, "touch", 1, "A", "x")
        n.flush(110)
        n.flush(112)                         # 還在等待期，不送
        self.assertEqual((len(self.sent), self.state()), (1, ["pending"]))
        n.flush(126)
        self.assertEqual((len(self.sent), self.state()), (2, ["sent"]))

    def test_unknown_and_rejected_are_not_resent(self):
        for e, st in ((notify.Unknown("t"), "unknown"), (notify.Rejected("t"), "failed")):
            n = self.make([e])
            n.add("a", "d", 100, 105, "touch", 1, "A", "x")
            n.flush(110)
            n.flush(200)
            self.assertEqual((len(self.sent), self.state()), (1, [st]))

    def test_crash_while_sending(self):
        n = self.make([])
        n.add("a", "d", 100, 105, "touch", 1, "A", "x")
        self.x("update notify_log set tg='sending'")
        notify.Notifier(self.q, self.x, self.sent.append, lambda: True).flush(110)
        self.assertEqual((self.sent, self.state()), ([], ["unknown"]))

    def test_disabled(self):
        n = self.make([], enabled=False)
        n.add("a", "d", 100, 105, "touch", 1, "A", "x")
        n.flush(110)
        self.assertEqual((self.sent, self.state()), ([], ["off"]))

    def test_errors_never_contain_token(self):
        old = os.environ.get("TELEGRAM_BOT_TOKEN")
        os.environ["TELEGRAM_BOT_TOKEN"] = "SECRET bad\n"
        try:
            with self.assertRaises(Exception) as c:
                notify.call("getMe")
            self.assertNotIn("SECRET", str(c.exception))
        finally:
            os.environ.pop("TELEGRAM_BOT_TOKEN")
            if old:
                os.environ["TELEGRAM_BOT_TOKEN"] = old


class TelegramHttp(unittest.TestCase):
    """用本機假的 Telegram 伺服器走完整 HTTP 流程。"""

    def test_status_codes(self):
        got, plan = [], []

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                got.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                code, body = plan.pop(0)
                if code == 0:
                    time.sleep(.6)
                    return
                self.send_response(code)
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def log_message(self, *a):
                pass

        web = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        keep = notify.API, notify.TIMEOUT, dict(os.environ)
        os.environ.update(TELEGRAM_BOT_TOKEN="1:T", TELEGRAM_CHAT_ID="7")
        notify.API, notify.TIMEOUT = f"http://127.0.0.1:{web.server_port}", .3
        try:
            plan.append((200, {"ok": True, "result": {"message_id": 1}}))
            self.assertEqual(notify.send("嗨"), {"message_id": 1})
            self.assertEqual((got[0][0], got[0][1]["chat_id"], got[0][1]["text"]), ("/bot1:T/sendMessage", "7", "嗨"))
            plan.append((429, {"parameters": {"retry_after": 42}}))
            with self.assertRaises(notify.Retry) as c:
                notify.send("x")
            self.assertEqual(c.exception.wait, 42)
            for code, err in ((502, notify.Retry), (401, notify.Rejected), (400, notify.Rejected), (0, notify.Unknown)):
                plan.append((code, {"description": "d"}))
                self.assertRaises(err, notify.send, "x")
            web.shutdown()
            web.server_close()
            self.assertRaises(notify.Retry, notify.send, "x")     # 連不上：確定沒送出，可重試
        finally:
            notify.API, notify.TIMEOUT = keep[:2]
            os.environ.clear()
            os.environ.update(keep[2])


class DayWindow(unittest.TestCase):
    def test_next_day(self):
        nd, w = tracker.Tracker.next_day, lambda d, h=0, m=0: A.wall(A.D(d), h, m)
        fri = "2026-12-18"
        self.assertEqual(str(nd(fri, [], w(fri, 20))), "2026-12-21")
        self.assertEqual(str(nd(fri, [], w("2026-12-22", 9))), "2026-12-22")      # 12/21 若休市就順延
        self.assertEqual(str(nd(fri, [[w("2026-12-22", 9)]], w("2026-12-23", 9))), "2026-12-22")

    def test_restart_and_unclosed_bar(self):
        tracker.srv = A.srv = server
        db, lock, sent = sqlite3.connect(":memory:"), threading.RLock(), []
        db.executescript(A.SCHEMA)
        for i in range(10):
            db.execute("insert into fut values (?,1000,1010,990,1000,1)", (f"2026-12-{i + 7:02d}",))
        db.execute("insert into levels(date,code,expiry,front,F,cw,pw,sd) values ('2026-12-16','X','2026-12-23',1,1000,1050,950,0)")
        t0 = A.wall(A.D("2026-12-16"), 16, 0)
        px = [1040] * 10 + [1052] * 5
        bars = [[t0 + i * 60, p, p, p, p, 1] for i, p in enumerate(px)]
        mk = lambda: tracker.Tracker(db, lock, sent.append, lambda: True)
        a = mk()
        a.step(bars[:14], t0 + 850)                                   # 第三根還沒收完
        a.note.flush(t0 + 850)
        self.assertEqual(sent, [])
        self.assertEqual(a.step(bars[:14], t0 + 910), t0 + 600)       # 最後一分鐘的成交還沒到，先等
        for tr in (a, mk(), mk()):
            self.assertEqual(tr.step(bars, t0 + 915), t0 + 900)
            tr.note.flush(t0 + 915)
        self.assertEqual(len(sent), 1)
        self.assertIn("收在 Call 集中區 1,050 之上", sent[0])


if __name__ == "__main__":
    unittest.main()
