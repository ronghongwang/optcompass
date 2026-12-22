#!/usr/bin/env python3
"""盤中追蹤：每根 5 分 K 收完後，用 playbook.Day 判斷價位與劇本，價位變化送進提醒佇列，劇本狀態只存檔。

    python3 tracker.py replay 2026-12-18    # 用歷史某一天重播，和回測結果逐筆比對
    python3 tracker.py replay all           # 重播所有同時有回測與本機分 K 的交易日

每次都從該交易日第一根 K 重算，資料庫用唯一鍵擋重複，所以重啟、斷線補資料都不會重複提醒。
劇本沒有通過第一階段驗證，因此不發提醒；playbook_log 是給第四階段檢討用的前向紀錄。
"""
import bisect
import concurrent.futures as cf
import datetime as dt
import json
import multiprocessing as mp
import os
import sqlite3
import sys
import threading
import time

import analytics as A
import notify
import playbook as P
import qfr

GRACE = 8            # K 棒收完後等幾秒再判斷，讓最後一筆成交進來
WAIT_MAX = 75        # 最後一分鐘的 K 還沒到時，最多再等多久
srv = None
live = None
SCHEMA = """
create table if not exists playbook(date text primary key, code text, expiry text, levels text, rules text, seen int);
create table if not exists playbook_log(date text, kind text, side int, stage text, outcome text, ts int, price real,
  level real, target real, confirm int, entry real, seen int, late int, rules text, primary key(date, kind, side, stage));
"""


def describe(a):
    n, p = a["name"], A.fnum(a["price"])
    title = {"touch": f"到價：{n} {p} 附近", "cross": f"5 分 K 收在 {n} {p} {'之上' if a['up'] else '之下'}",
             "back": f"5 分 K 收回 {n} {p} {'之上' if a['up'] else '之下'}"}[a["kind"]]
    ext = f"這根{'最低' if a['up'] else '最高'} {A.fnum(a['ext'])}，" if a["kind"] == "touch" else ""
    return title, f"{ext}收盤 {A.fnum(a['close'])}，距價位 {A.fnum(abs(a['close'] - a['price']))} 點"


class Tracker:
    def __init__(self, db, lock, send=notify.send, enabled=notify.configured):
        self.db, self.lock = db, lock
        with lock:
            db.executescript(SCHEMA + notify.SCHEMA)
        self.note = notify.Notifier(self.q, self.x, send, enabled)
        self.day = self.info = self._qkey = None
        self._states, self._ends, self._old = [], [], (None, [])

    def q(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def x(self, sql, args=()):
        with self.lock:
            n = self.db.execute(sql, args).rowcount
            self.db.commit()
            return n

    # ---------- 輸入 ----------
    def levels(self, now):
        """現在該用哪一天的盤後籌碼。第一次用到就存檔，整個交易日不再變動。"""
        for d, code, expiry, F, cw, pw, sd in self.q("select date,code,expiry,F,cw,pw,sd from levels where front=1 "
                                                     "order by date desc limit 5"):
            if A.wall(A.D(d), 16, 0) > now:
                continue
            row = self.q("select code,expiry,levels from playbook where date=?", (d,))
            if row:
                return d, row[0][0], row[0][1], json.loads(row[0][2])
            rng = [r[0] for r in self.q("select h-l from fut where date<=? order by date desc limit 10", (d,))]
            oi = {cp: dict(self.q("select k,oi from oi where date=? and code=? and cp=?", (d, code, cp))) for cp in "CP"}
            lv = P.day_levels(F, cw, pw, sd, *A.tolerances(F, sum(rng) / len(rng)), oi)
            self.x("insert or ignore into playbook values (?,?,?,?,?,?)", (d, code, expiry, json.dumps(lv), P.RULES_VERSION, now))
            return d, code, expiry, lv
        return None

    @staticmethod
    def next_day(d, bars, now):
        """d 的下一個交易日：看哪一天真的有日盤成交；還沒有就取下一個還沒過完的平日（連假會自動順延）。"""
        i = bisect.bisect_left(bars, [A.wall(A.D(d) + A.DAY)])
        for b in bars[i:]:
            if 525 <= b[0] % 86400 // 60 < 825:
                return A.from_wall(b[0]).date()
        n, t = A.D(d) + A.DAY, A.from_wall(now)
        while n.weekday() >= 5 or n < t.date() or (n == t.date() and t.hour * 60 + t.minute >= 840):
            n += A.DAY
        return n

    def q_at(self, bars, i, now):
        """回傳「時間 t 當下已收完的 60 分 QFR 狀態」查詢函式。"""
        # bars[:i] 是本交易日之前的分 K，內容沒變就沿用上次的歸併結果（切點在整點，不會切開同一根）。
        # 超過 11 天的只讀定案檔，不會再變，所以只檢查最近約 20 天的內容
        sig = (i, bars[0][0] if bars else 0, sum(b[1] + 3 * b[2] + 5 * b[3] + 7 * b[4] for b in bars[max(0, i - 20000):i]))
        if sig != self._old[0]:
            self._old = (sig, srv._agg(bars[:i], 60))
        c60 = [c for c in self._old[1] + srv._agg(bars[i:], 60) if c[0] + 3600 <= now]
        key, params = hash(tuple(map(tuple, c60))), qfr.load_params("60", symbol="TXF", market="TAIFEX")
        if key != self._qkey:
            self._states = qfr.run(c60, params, "TXF", "60")[0]
            self._ends, self._qkey = [s["timestamp"] + 3600 for s in self._states], key
        warm = qfr.warmup_bars(params)

        def at(t):
            k = bisect.bisect_right(self._ends, t) - 1
            return self._states[k] if k >= warm and qfr.ready(self._states[k]) else None
        return at

    def flow_at(self, code, t):
        r = self.q("select sum(cnet-pnet) from flow where code=? and ts>=? and ts<?", (code, t - P.CONFIRM_SEC, t))
        return r[0][0]

    # ---------- 判斷 ----------
    def step(self, bars, now):
        """bars：到目前為止的 1 分 K（約 400 天）。回傳最後判斷到的 5 分 K 收盤時間，沒有則為 None。"""
        got = self.levels(now)
        if not got:
            self.info = {"phase": "尚無盤後籌碼"}
            return None
        d, code, expiry, lv = got
        n = self.next_day(d, bars, now)
        t0, end = A.wall(A.D(d), 16, 0), A.wall(n, 13, 30) if expiry == str(n) else A.wall(n, 13, 45)
        i, j = (bisect.bisect_left(bars, [t]) for t in (t0, min(end, now)))
        b5 = [b for b in srv._agg(bars[i:j], 5) if b[0] + P.BAR <= now - GRACE]
        if b5 and bars[j - 1][0] < b5[-1][0] + P.BAR - 60 and now < b5[-1][0] + P.BAR + WAIT_MAX:
            b5.pop()                                       # 最後一分鐘的成交還沒進來
        at, day = self.q_at(bars, i, now), P.Day(lv)
        for b in b5:
            t = b[0] + P.BAR
            day.on_bar(b, at(t), self.flow_at(code, t))
        over = now >= end + GRACE
        if over and b5:
            day.finish(b5[-1][0] + P.BAR, b5[-1][4])
        self.save(d, day, now)
        self.day = day
        self.info = {"phase": "本交易日已結束，等待新的盤後籌碼" if over else "追蹤中", "date": d, "ndate": str(n), "code": code,
                     "end": end, "last_bar": b5[-1][0] + P.BAR if b5 else None, "close": b5[-1][4] if b5 else None,
                     "over": over}
        return self.info["last_bar"]

    def save(self, d, day, now):
        for e in day.log:
            self.x("insert or ignore into playbook_log values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (d, e["kind"], e["side"], e["stage"], e["outcome"], e["ts"], e["price"], e["level"], e["target"],
                    e["confirm"], e["entry"], now, int(now - e["ts"] > notify.LATE), P.RULES_VERSION))
        for a in day.alerts:
            self.note.add(f"{d}:{a['price']:.2f}:{a['kind']}", d, a["ts"], now, a["kind"], a["price"], *describe(a))

    def snapshot(self):
        info = dict(self.info or {"phase": "啟動中"})
        if self.day and info.get("date"):
            info["levels"] = [{"name": "／".join(i["names"]), "price": i["price"], "status": i["status"]}
                              for i in sorted(self.day.watch.items.values(), key=lambda i: -i["price"]) if i.get("active")]
            info["setups"] = self.q("select count(*) from playbook_log where date=? and stage='trigger'", (info["date"],))[0][0]
        cols = ("id", "date", "ts", "seen", "kind", "price", "title", "detail", "late", "tg", "err")
        info["alerts"] = [dict(zip(cols, r)) for r in
                          self.q(f"select {','.join(cols)} from notify_log order by ts desc, id desc limit 300")]
        info["telegram"] = notify.configured()
        return info


# ---------- 背景執行 ----------
_err = _job = None


def loop():
    global _err
    done = tried = 0
    while True:
        try:
            now = srv.wall_now()
            target = (now - GRACE) // P.BAR * P.BAR          # 最近一根應該已收完的 5 分 K
            due = target > done if A.in_session() else now - tried >= 300
            if due and A.state["ready"]:
                tried = now
                srv._live_cache.pop("kline", None)           # 快取可能是 K 棒收完前抓的
                last = live.step(srv.minute_bars(srv.QFR_TFS["60"]), srv.wall_now())
                if (last or 0) >= target or now > target + WAIT_MAX + 30:
                    done = target
            live.note.flush(srv.wall_now())
            _err = None
        except Exception as e:
            _err = f"{type(e).__name__}: {e}"
        time.sleep(5)


def status():
    if not live:
        return {"phase": "尚未啟動", "alerts": [], "telegram": notify.configured()}
    return dict(live.snapshot(), err=_err, now=srv.wall_now())


def start(server_module):
    global srv, live
    srv = server_module
    live = Tracker(A._db, A._lock)
    threading.Thread(target=loop, daemon=True).start()


# ---------- 重播 ----------
def replay_day(src, all_bars, d, ts, restart=37):
    """用模擬時鐘逐根重播 d 盤後的交易日；中途反覆重建 Tracker 模擬程式重啟。回傳 (劇本紀錄, 提醒, 送出的訊息)。"""
    db, sent = sqlite3.connect(":memory:"), []
    for t in ("levels", "fut", "oi", "flow"):
        db.execute(src.execute("select sql from sqlite_master where name=?", (t,)).fetchone()[0])
    cond = {"levels": "date=?", "fut": "date<=?", "oi": "date=?"}
    for t, c in cond.items():
        rows = src.execute(f"select * from {t} where {c}", (d,)).fetchall()
        db.executemany(f"insert into {t} values ({','.join('?' * len(rows[0]))})", rows)
    t0 = A.wall(A.D(d), 16, 0)
    rows = src.execute("select * from flow where ts>=? and ts<?", (t0 - 3600, t0 + 5 * 86400)).fetchall()
    db.executemany(f"insert into flow values ({','.join('?' * 9)})", rows)
    lock, mk = threading.RLock(), lambda: Tracker(db, lock, sent.append, lambda: True)
    tr, k = mk(), 0
    first, i0 = bisect.bisect_left(ts, t0 - srv.QFR_TFS["60"] * 86400), bisect.bisect_left(ts, t0)
    ends = sorted({b[0] + P.BAR for b in srv._agg(all_bars[i0:bisect.bisect_left(ts, t0 + 12 * 86400)], 5)})
    for e in ends:
        k += 1
        if k % restart == 0:
            tr = mk()
        now = e + GRACE + 2
        tr.step(all_bars[first:bisect.bisect_left(ts, now)], now)
        tr.note.flush(now)
        if tr.info.get("over"):
            break
    return tr.q("select kind,side,stage,outcome,ts,price,level,target,late from playbook_log"), \
        tr.q("select key,ts,kind,price,title,tg,late from notify_log order by ts,id"), sent


def replay_check(d):
    bars, ts, want = _job
    src = sqlite3.connect(f"file:{os.path.join(srv.DATA, 'hist.db')}?mode=ro", uri=True)
    log, notes, sent = replay_day(src, bars, d, ts)
    trig = {(k, s): t for k, s, stage, _, t, *_ in log if stage == "trigger"}
    got = {(k, s, trig[(k, s)], o, t, round(p, 2)) for k, s, stage, o, t, p, *_ in log if stage == "exit" and o != "WAIT"}
    w = want.get(d, set())
    once = all(sum(m.count(f"• {n[4]}\n") for m in sent) == sum(x[4] == n[4] for x in notes) for n in notes)
    ok = got == w and once and all(n[5] == "sent" for n in notes) and not any(r[-1] for r in log if r[2] == "trigger")
    text = f"{d}  劇本 {len(got)} 筆／回測 {len(w)} 筆  提醒 {len(notes)} 則、合併成 {len(sent)} 則訊息  {'一致' if ok else '不一致'}"
    if not ok:
        text += f"\n   只在重播：{sorted(got - w)}\n   只在回測：{sorted(w - got)}\n   各送一次：{once}"
    return d, ok, len(got), len(notes), text, "\n".join(sent)


def replay(arg):
    global srv
    import server
    srv = A.srv = server
    src = sqlite3.connect(f"file:{os.path.join(srv.DATA, 'hist.db')}?mode=ro", uri=True)
    with open(os.path.join(srv.DATA, "playbook_backtest.json"), encoding="utf-8") as fh:
        bt = json.load(fh)
    want = {}
    for t in bt["trades"]:
        want.setdefault(t["date"], set()).add((t["kind"], t["side"], t["trigger_ts"], t["outcome"], t["exit_ts"], round(t["exit"], 2)))
    bars = []
    for name in sorted(os.listdir(srv.KBAR_DIR)):
        bars += srv._read_json(os.path.join(srv.KBAR_DIR, name)) or []
    bars.sort()
    ts = [b[0] for b in bars]
    c60 = srv._agg(bars, 60)                                 # 本機分 K 不夠暖機的日子系統不判斷方向，不能拿來比對
    warm = c60[qfr.warmup_bars(qfr.load_params("60", symbol="TXF", market="TAIFEX"))][0] + 3600
    # 容許距離用近 10 個交易日振幅，本機日 K 不足 10 天的起始日同樣不比對
    d10 = src.execute("select date from fut order by date limit 1 offset 9").fetchone()[0]
    dates = [r[0] for r in src.execute("select distinct date from levels where front=1 and date>=? order by date", (d10,))
             if warm <= A.wall(A.D(r[0]), 16, 0) and r[0] <= bt["to"]] if arg == "all" else arg.split(",")
    bad = total = alerts = 0
    global _job
    _job = (bars, ts, want)
    with cf.ProcessPoolExecutor(min(6, len(dates)), mp_context=mp.get_context("fork")) as ex:
        for d, ok, n, m, text, body in ex.map(replay_check, dates):
            bad, total, alerts = bad + (not ok), total + n, alerts + m
            print(text, flush=True)
            if len(dates) == 1:
                print(body)
    print(f"共 {len(dates)} 個交易日、{total} 筆劇本、{alerts} 則提醒；不一致 {bad} 天")
    return 1 if bad else 0


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "replay":
        sys.exit(replay(sys.argv[2]))
    print(__doc__)
