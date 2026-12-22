#!/usr/bin/env python3
"""提醒佇列與 Telegram 發送。提醒先寫進 notify_log（唯一鍵去重複），再由背景執行緒送出。

    python3 notify.py chat    # 先對機器人說一句話，再執行：列出可用的 TELEGRAM_CHAT_ID
    python3 notify.py test    # 送一則測試訊息

金鑰放在 .env：TELEGRAM_BOT_TOKEN、TELEGRAM_CHAT_ID。沒設定時只有網頁內的標記與提示音。
金鑰是網址的一部分，因此這裡不沿用 server.http()（它會把網址交給 curl），錯誤訊息也只留狀態碼與說明。
"""
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request

API = "https://api.telegram.org"
TIMEOUT = 15
LATE = 600          # K 棒收完超過這個秒數才發現（重啟、斷線）：只留紀錄，不補發
MAX_TRIES = 6
SCHEMA = """
create table if not exists notify_log(id integer primary key, key text unique, date text, ts int, seen int,
  kind text, price real, title text, detail text, late int, tg text, tries int default 0, err text);
create index if not exists notify_ts on notify_log(ts);
"""


class Retry(Exception):
    def __init__(self, msg, wait=15):
        super().__init__(msg)
        self.wait = wait


class Unknown(Exception):
    """訊息已送出但沒收到回應：可能已送達，為避免重複提醒不再重送。"""


class Rejected(Exception):
    """設定錯誤（金鑰、聊天室不對），重試沒有用。"""


def configured():
    return bool(os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"))


def call(method, body=None):
    req = urllib.request.Request(f"{API}/bot{os.environ.get('TELEGRAM_BOT_TOKEN', '')}/{method}",
                                 data=json.dumps(body or {}).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read()).get("result")
    except urllib.error.HTTPError as e:
        try:
            j = json.loads(e.read())
        except Exception:
            j = {}
        msg = f"HTTP {e.code} {j.get('description', '')}".strip()
        if e.code == 429:
            raise Retry(msg, (j.get("parameters") or {}).get("retry_after", 30)) from None
        if e.code >= 500:
            raise Retry(msg) from None
        raise Rejected(msg) from None
    except urllib.error.URLError as e:      # 還沒連上：訊息一定沒送出，可以重試
        if isinstance(e.reason, (socket.timeout, TimeoutError)):
            raise Unknown("連線逾時") from None
        raise Retry("連不到 Telegram") from None
    except (OSError, ValueError):
        raise Unknown("回應中斷") from None
    except Exception as e:                  # 例如金鑰含不合法字元；不帶出內容以免洩漏
        raise Rejected(type(e).__name__) from None


def send(text):
    return call("sendMessage", {"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text,
                                "link_preview_options": {"is_disabled": True}})


class Notifier:
    def __init__(self, q, x, send=send, enabled=configured):
        self.q, self.x, self.send, self.enabled = q, x, send, enabled
        self.wait_until = 0
        # 上次程式在送出途中結束：不知道有沒有送達，不重送
        x("update notify_log set tg='unknown', err='程式在送出途中結束' where tg='sending'")

    def add(self, key, date, ts, now, kind, price, title, detail):
        """同一個 key 只會存一筆；回傳是否為新提醒。"""
        late = now - ts > LATE
        return self.x("insert or ignore into notify_log(key,date,ts,seen,kind,price,title,detail,late,tg) "
                      "values (?,?,?,?,?,?,?,?,?,?)", (key, date, ts, now, kind, price, title, detail, int(late),
                      "late" if late else "pending" if self.enabled() else "off")) > 0

    def flush(self, now):
        """把待送的提醒依 K 棒合併成一則送出。now 是牆上秒數。"""
        if now < self.wait_until:
            return
        self.x("update notify_log set tg='late' where tg='pending' and ts<?", (now - LATE,))
        by = {}
        for i, ts, title, detail, tries in self.q("select id,ts,title,detail,tries from notify_log "
                                                  "where tg='pending' order by ts,id"):
            by.setdefault(ts, []).append((i, title, detail, tries))
        for ts, rows in by.items():
            ids = [r[0] for r in rows]
            mark = ",".join("?" * len(ids))

            def put(tg, err=None):
                self.x(f"update notify_log set tg=?, err=? where id in ({mark})", (tg, err, *ids))

            self.x(f"update notify_log set tg='sending', tries=tries+1 where id in ({mark})", ids)
            try:
                self.send(f"期權羅盤 {time.strftime('%m/%d %H:%M', time.gmtime(ts))}\n"
                          + "\n".join(f"• {t}\n  {d}" for _, t, d, _ in rows) + "\n價位通知，不是買賣建議")
                put("sent")
            except Retry as e:
                self.wait_until = now + e.wait
                put("failed" if max(r[3] for r in rows) + 1 >= MAX_TRIES else "pending", str(e))
                return
            except Unknown as e:
                put("unknown", str(e))
            except Exception as e:
                put("failed", str(e) if isinstance(e, Rejected) else type(e).__name__)


def main(cmd):
    import server
    server.load_env()
    if not os.environ.get("TELEGRAM_BOT_TOKEN"):
        print("請先在 .env 加上 TELEGRAM_BOT_TOKEN")
        return 1
    try:
        if cmd == "chat":
            chats = {}
            for u in call("getUpdates") or []:
                c = (u.get("message") or u.get("channel_post") or {}).get("chat")
                if c:
                    chats[c["id"]] = c.get("title") or c.get("first_name") or c.get("username") or ""
            for i, n in chats.items():
                print(f"TELEGRAM_CHAT_ID={i}    # {n}")
            if not chats:
                print("沒有找到對話：請先在 Telegram 對機器人說一句話，再執行一次")
            return 0 if chats else 1
        if cmd == "test":
            if not configured():
                print("請先在 .env 加上 TELEGRAM_CHAT_ID（可用 python3 notify.py chat 查詢）")
                return 1
            send("期權羅盤測試訊息：Telegram 提醒已接通")
            print("已送出")
            return 0
    except Exception as e:
        print("失敗：", e)
        return 1
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else ""))
