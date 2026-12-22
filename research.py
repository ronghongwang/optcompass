#!/usr/bin/env python3
"""劇本回測用的長期歷史庫（data/research.db）與回測報告。與線上系統的 hist.db 分開，互不影響。

    python3 research.py sync        # 回補 2022 年至今的分 K 與盤後未平倉（可中斷續跑）
    python3 research.py backtest    # 依 playbook.py 的規則跑回測，輸出 data/playbook_backtest.json
"""
import calendar
import concurrent.futures as cf
import datetime as dt
import os
import sqlite3
import sys

import server as srv

DB = os.path.join(srv.DATA, "research.db")
START = dt.date(2022, 1, 3)
DAY = dt.timedelta(days=1)
SCHEMA = """
create table if not exists bar(ts int, code text, o real, h real, l real, c real, v int,
  primary key(ts, code)) without rowid;
create table if not exists oi(date text, code text, k real, cp text, oi int, vol int, px real,
  primary key(date, code, k, cp)) without rowid;
create table if not exists fut(date text primary key, o real, h real, l real, c real, v int);
create table if not exists done(k text primary key);
"""


def connect():
    db = sqlite3.connect(DB)
    db.execute("pragma journal_mode=wal")
    db.executescript(SCHEMA)
    return db


def fetch_bars(d):
    """某日曆日台指期 1 分 K，保留成交量前兩大的月份（結算日前後兩個月份都要）。"""
    rows = [r for r in srv.finmind("TaiwanFuturesKBar", "TX", str(d)) if "/" not in r["contract_date"]]
    vol = {}
    for r in rows:
        vol[r["contract_date"]] = vol.get(r["contract_date"], 0) + r["volume"]
    keep = set(sorted(vol, key=vol.get)[-2:])
    base = calendar.timegm(d.timetuple())
    return [(base + int(r["minute"][:2]) * 3600 + int(r["minute"][3:5]) * 60, r["contract_date"],
             r["open"], r["high"], r["low"], r["close"], r["volume"]) for r in rows if r["contract_date"] in keep]


def fetch_oi(d, e):
    rows = srv.finmind_get(srv.FINMIND, {"dataset": "TaiwanOptionDaily", "data_id": "TXO",
                                         "start_date": str(d), "end_date": str(e)}, timeout=240)
    return [(r["date"], r["contract_date"], r["strike_price"], "C" if r["call_put"] == "call" else "P",
             r["open_interest"], r["volume"], r["settlement_price"] or r["close"])
            for r in rows if r["trading_session"] == "position" and (r["open_interest"] or r["volume"])]


def sync():
    db, today = connect(), srv.now_tpe().date()
    done = {r[0] for r in db.execute("select k from done")}
    fails = []

    def run(jobs, fn, sql, workers, final):
        with cf.ThreadPoolExecutor(workers) as ex:
            futs = {ex.submit(fn, *a): (key, a) for key, a in jobs}
            for n, f in enumerate(cf.as_completed(futs), 1):
                key, a = futs[f]
                try:
                    rows = f.result()
                except Exception as e:
                    fails.append(f"{key}: {e}")
                    continue
                db.executemany(sql, rows)
                if final(a):
                    db.execute("insert or ignore into done values (?)", (key,))
                db.commit()
                if n % 100 == 0 or n == len(jobs):
                    print(f"{key[:3]} {n}/{len(jobs)}", flush=True)

    days = [START + DAY * i for i in range((today - START).days + 1)]
    run([(f"bar:{d}", (d,)) for d in days if d.weekday() != 6 and f"bar:{d}" not in done], fetch_bars,
        "insert or replace into bar values (?,?,?,?,?,?,?)", 6, lambda a: (today - a[0]).days >= 5)
    spans, d = [], START
    while d <= today:
        e = min(d + DAY * 29, today)
        spans.append((f"oi:{d}", (d, e)))
        d = e + DAY
    run([s for s in spans if s[0] not in done], fetch_oi, "insert or replace into oi values (?,?,?,?,?,?,?)", 3,
        lambda a: (today - a[1]).days >= 5)
    best = {}
    for r in srv.finmind("TaiwanFuturesDaily", "TX", str(START)):
        if r["trading_session"] == "position" and "/" not in r["contract_date"]:
            b = best.get(r["date"])
            if b is None or r["volume"] > b[5]:
                best[r["date"]] = (r["date"], r["open"], r["max"], r["min"], r["close"], r["volume"])
    db.executemany("insert or replace into fut values (?,?,?,?,?,?)", list(best.values()))
    db.commit()
    for t in ("bar", "oi", "fut"):
        col = "ts" if t == "bar" else "date"
        print(t, db.execute(f"select count(*), min({col}), max({col}) from {t}").fetchone())
    print("失敗", len(fails), fails[:5])
    return not fails


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "sync":
        sys.exit(0 if sync() else 1)
    if cmd == "backtest":
        import playbook_backtest
        sys.exit(playbook_backtest.main())
    print(__doc__)
