"""Vercel 進入點：網頁由 Vercel 直接提供，這支函式只處理 /api/* 與 /healthz。

Vercel 沒有常駐程式也沒有永久硬碟，因此和 server.py 直接執行時有三點不同：
  - 資料放在 /tmp，啟動時由部署時附上的 seed/ 複製過來（deploy/vercel_seed.py 產生）
  - 沒有背景執行緒：網頁每 10 秒查詢 /api/playbook 時，順便更新歷史庫或判斷新的 5 分 K
  - 不發 Telegram，也不累積前向紀錄；每週檢討顯示的是部署當時的快照
"""
import os
import shutil
import sqlite3
import sys
import threading
import time
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEED = os.path.join(ROOT, "seed")
DATA = os.environ.setdefault("DATA_DIR", "/tmp/optcompass")
if os.path.isdir(SEED):
    shutil.copytree(SEED, DATA, dirs_exist_ok=True)
sys.path.insert(0, ROOT)

import analytics
import playbook
import review
import server
import tracker

SYNC_OPEN, SYNC_CLOSED = 600, 1800   # 盤中、盤後各隔幾秒更新一次歷史庫

analytics.attach(server)
tracker.attach(server, enabled=lambda: False)
_busy = threading.Lock()
_done = {"bar": 0, "sync": 0.0}


def judge():
    """有新收完的 5 分 K 就重新判斷。回傳這次是否有做事。"""
    now = server.wall_now()
    target = (now - tracker.GRACE) // playbook.BAR * playbook.BAR
    if target <= _done["bar"] or (_done["bar"] and not analytics.in_session()):
        return False
    server._live_cache.pop("kline", None)
    last = tracker.live.step(server.minute_bars(server.QFR_TFS["60"]), now)
    if (last or 0) >= target or now > target + tracker.WAIT_MAX + 30 or not analytics.in_session():
        _done["bar"] = target
    return True


def sync():
    if time.time() - _done["sync"] < (SYNC_OPEN if analytics.in_session() else SYNC_CLOSED):
        return
    _done["sync"] = time.time()
    try:
        analytics.cycle()
    except Exception as e:
        analytics.state.update(err=f"{type(e).__name__}: {e}", phase="發生錯誤，稍後重試")
    _done["bar"] = 0      # 可能有新的盤後籌碼，下一次重新判斷


def refresh():
    """每次請求只做一件事，讓第一次開頁面先看到追蹤結果，下一次才更新歷史庫。"""
    if not _busy.acquire(blocking=False):
        return
    try:
        if not judge():
            sync()
        tracker._err = None
    except Exception as e:
        tracker._err = f"{type(e).__name__}: {e}"
    finally:
        _busy.release()


def report():
    """每週檢討只讀部署時附上的紀錄，不混入這裡事後補算的結果。"""
    f = os.path.join(SEED, "hist.db")
    bt = review.backtest(os.path.join(SEED, "playbook_backtest.json"))
    if not os.path.exists(f):
        return dict(review.build(lambda *a: [], None, bt), now=server.wall_now())
    db = sqlite3.connect(f"file:{urllib.parse.quote(f)}?mode=ro&immutable=1", uri=True)
    try:
        r = review.build(lambda sql, args=(): db.execute(sql, args).fetchall(), None, bt)
        at = db.execute("select v from meta where k='seed_at'").fetchone()
    finally:
        db.close()
    return dict(r, now=server.wall_now(), snapshot=at and at[0])


tracker.report = report


class handler(server.Handler):
    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path != "/healthz" and not path.startswith("/api/"):
            return self.send_json({"error": "找不到"}, 404)
        if path == "/api/playbook":
            refresh()
        return super().do_GET()

    def do_HEAD(self):
        self.send_json({}, 405)
