#!/usr/bin/env python3
"""把 data/ 裡 Vercel 需要的資料複製成 seed/，部署時一起上傳。不會改動 data/，追蹤程式執行中也能用。

    python3 deploy/vercel_seed.py
"""
import datetime as dt
import os
import shutil
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA, SEED = os.environ.get("DATA_DIR") or os.path.join(ROOT, "data"), os.path.join(ROOT, "seed")


def fill_flow():
    """補齊近 5 日的選擇權逐筆，只寫進 seed/；線上第一次打開履約價明細才不用等下載。"""
    os.environ["DATA_DIR"] = SEED
    sys.path.insert(0, ROOT)
    import server
    today = server.now_tpe().date()
    for i in range(1, 6):
        d = today - dt.timedelta(days=i)
        if server.flow_day(d, "", "", False) is None:
            server.flow_day(d, "", "")
            print(f"補逐筆成交 {d}：{'完成' if os.path.exists(os.path.join(SEED, 'flow', str(d), '_done')) else '尚無資料'}")


def main():
    shutil.rmtree(SEED, ignore_errors=True)
    os.makedirs(SEED)
    for d in ("kbar", "kbar_live", "flow"):
        if os.path.isdir(os.path.join(DATA, d)):
            shutil.copytree(os.path.join(DATA, d), os.path.join(SEED, d), ignore=shutil.ignore_patterns("*.tmp"))
    for f in ("eod.json", "playbook_backtest.json"):
        if os.path.exists(os.path.join(DATA, f)):
            shutil.copy2(os.path.join(DATA, f), SEED)
    src = sqlite3.connect(f"file:{os.path.join(DATA, 'hist.db')}?mode=ro", uri=True)
    dst = sqlite3.connect(os.path.join(SEED, "hist.db"))
    src.backup(dst)                      # 資料庫正在寫入時也能取得一致的副本
    dst.execute("pragma journal_mode=delete")
    at = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y/%m/%d %H:%M")
    dst.execute("insert or replace into meta values ('seed_at', ?)", (at,))
    dst.commit()
    dst.execute("vacuum")
    dst.close()
    src.close()
    fill_flow()
    size = sum(os.path.getsize(os.path.join(p, f)) for p, _, fs in os.walk(SEED) for f in fs)
    print(f"seed/ 完成：{size / 1e6:.0f} MB（{at}）")


if __name__ == "__main__":
    main()
