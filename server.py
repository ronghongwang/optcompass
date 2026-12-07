#!/usr/bin/env python3
"""期權羅盤 — 台指選擇權籌碼分析系統（後端）

純標準函式庫，無需安裝套件：
    python3 server.py            # 預設 http://localhost:8765
    PORT=9000 python3 server.py

資料來源（皆為公開資料）：
  - 盤後未平倉 / 三大法人：FinMind 開放資料 API（資料源自臺灣期貨交易所）
  - 盤中即時報價（含夜盤）：臺灣期貨交易所行情資訊網
  - 台指期分 K 與即時快照：FinMind（需 FINMIND_TOKEN，贊助方案）；無 token 時退回期交所行情
環境變數 FINMIND_TOKEN：可寫在專案根目錄的 .env（不進版控）。
"""
import calendar
import concurrent.futures
import datetime as dt
import json
import os
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(ROOT, "web")
DATA = os.path.join(ROOT, "data")
KBAR_DIR = os.path.join(DATA, "kbar")
os.makedirs(KBAR_DIR, exist_ok=True)


def load_env():
    p = os.path.join(ROOT, ".env")
    if not os.path.exists(p):
        return
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


load_env()

FINMIND = "https://api.finmindtrade.com/api/v4/data"
FINMIND_SNAP = "https://api.finmindtrade.com/api/v4/taiwan_futures_snapshot"
MIS = "https://mis.taifex.com.tw/futures/api/"
TPE = dt.timezone(dt.timedelta(hours=8))
EOD_TTL = 30 * 60
LIVE_TTL = 10


def now_tpe():
    return dt.datetime.now(TPE)


def http(url, body=None, headers=None, timeout=60):
    """GET/POST，回傳 bytes。urllib 憑證有問題時改用 curl。"""
    headers = dict(headers or {})
    headers.setdefault("User-Agent", "Mozilla/5.0 (options-dashboard)")
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    try:
        req = urllib.request.Request(url, data=data, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except Exception:
        cmd = ["curl", "-s", "--fail", "-m", str(timeout), url]
        for k, v in headers.items():
            cmd += ["-H", f"{k}: {v}"]
        if data is not None:
            cmd += ["--data-binary", data.decode()]
        return subprocess.run(cmd, capture_output=True, check=True).stdout


def finmind_get(url, q, timeout=120):
    headers = {}
    token = os.environ.get("FINMIND_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    j = json.loads(http(url + "?" + urllib.parse.urlencode(q), headers=headers, timeout=timeout))
    if j.get("status") != 200:
        raise RuntimeError(f"FinMind {q.get('dataset') or 'snapshot'}: {j.get('msg')}")
    return j["data"]


def finmind(dataset, data_id, start):
    return finmind_get(FINMIND, {"dataset": dataset, "data_id": data_id, "start_date": start})


# ---------- 合約到期日 ----------
def nth_weekday(year, month, weekday, n):
    days = [d for d in calendar.Calendar().itermonthdates(year, month)
            if d.month == month and d.weekday() == weekday]
    return days[min(n, len(days)) - 1]


def expiry_of(code):
    """202611 → 第三個週三；202611W4 → 第四個週三；202611F3 → 第三個週五。"""
    y, m, suf = int(code[:4]), int(code[4:6]), code[6:]
    if not suf:
        return nth_weekday(y, m, 2, 3)
    wd = 2 if suf[0] == "W" else 4
    return nth_weekday(y, m, wd, int(suf[1:]))


def contract_label(code):
    suf = code[6:]
    kind = "月選" if not suf else ("週三選" if suf[0] == "W" else "週五選")
    e = expiry_of(code)
    return f"{kind} {e.month}/{e.day} 結算"


# ---------- 盤後資料 ----------
def build_eod():
    today = now_tpe().date()
    rows = []
    for back in (8, 16):
        rows = [r for r in finmind("TaiwanOptionDaily", "TXO", str(today - dt.timedelta(days=back)))
                if r["trading_session"] == "position"]
        dates = sorted({r["date"] for r in rows})
        if len(dates) >= 2:
            break
    if not rows:
        raise RuntimeError("查無選擇權盤後資料")
    D = dates[-1]
    P = dates[-2] if len(dates) > 1 else None

    def table(date):
        t = {}
        for r in rows:
            if r["date"] == date:
                t[(r["contract_date"], r["strike_price"], r["call_put"])] = r
        return t

    cur, prev = table(D), (table(P) if P else {})
    contracts = {}
    for (code, k, cp), r in cur.items():
        s = contracts.setdefault(code, {}).setdefault(k, [k, 0, 0, 0, 0, 0, 0, 0, 0])
        off = 1 if cp == "call" else 5
        p = prev.get((code, k, cp))
        s[off] = r["open_interest"]
        s[off + 1] = r["open_interest"] - (p["open_interest"] if p else 0)
        s[off + 2] = r["volume"]
        s[off + 3] = r["settlement_price"] or r["close"]
    out_contracts = []
    for code, strikes in contracts.items():
        lst = [v for _, v in sorted(strikes.items()) if v[1] or v[5] or v[3] or v[7]]
        try:
            exp = expiry_of(code)
        except Exception:
            continue
        out_contracts.append({
            "code": code, "expiry": str(exp), "label": contract_label(code),
            "total_oi": sum(v[1] + v[5] for v in lst), "strikes": lst,
        })
    out_contracts.sort(key=lambda c: (c["expiry"], c["code"]))

    pc = {}
    for r in rows:
        d = pc.setdefault(r["date"], {"date": r["date"], "call_oi": 0, "put_oi": 0})
        d["call_oi" if r["call_put"] == "call" else "put_oi"] += r["open_interest"]
    pc_trend = []
    for d in sorted(pc.values(), key=lambda x: x["date"]):
        d["ratio"] = round(d["put_oi"] / d["call_oi"], 4) if d["call_oi"] else None
        pc_trend.append(d)

    start45 = str(today - dt.timedelta(days=45))
    fut = {}
    for r in finmind("TaiwanFuturesDaily", "TX", start45):
        if r["trading_session"] != "position" or "/" in r["contract_date"]:
            continue
        b = fut.get(r["date"])
        if b is None or r["volume"] > b["v"]:
            fut[r["date"]] = {"date": r["date"], "o": r["open"], "h": r["max"], "l": r["min"],
                              "c": r["close"], "v": r["volume"], "oi": r["open_interest"]}

    def who(name):
        return "foreign" if name.startswith("外資") else ("trust" if name.startswith("投信") else "dealer")

    inst_fut = {}
    for r in finmind("TaiwanFuturesInstitutionalInvestors", "TX", start45):
        d = inst_fut.setdefault(r["date"], {"date": r["date"]})
        d[who(r["institutional_investors"])] = (
            r["long_open_interest_balance_volume"] - r["short_open_interest_balance_volume"])
    inst_opt = {}
    for r in finmind("TaiwanOptionInstitutionalInvestors", "TXO", start45):
        d = inst_opt.setdefault(r["date"], {"date": r["date"]})
        w = d.setdefault(who(r["institutional_investors"]), {})
        side = "c" if r["call_put"] in ("買權", "call") else "p"
        w["b" + side] = r["long_open_interest_balance_amount"]
        w["s" + side] = r["short_open_interest_balance_amount"]
        w["b" + side + "_v"] = r["long_open_interest_balance_volume"]
        w["s" + side + "_v"] = r["short_open_interest_balance_volume"]

    return {
        "asof": D, "prev": P, "generated": now_tpe().isoformat(timespec="seconds"),
        "contracts": out_contracts, "pc_trend": pc_trend,
        "fut": [fut[k] for k in sorted(fut)],
        "inst_fut": [inst_fut[k] for k in sorted(inst_fut)],
        "inst_opt": [inst_opt[k] for k in sorted(inst_opt)],
    }


_eod = {"data": None, "ts": 0, "busy": False, "err": None}
_eod_lock = threading.Lock()
EOD_FILE = os.path.join(DATA, "eod.json")


def _refresh_eod():
    try:
        d = build_eod()
        with open(EOD_FILE, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        _eod.update(data=d, ts=time.time(), err=None)
    except Exception as e:  # 保留舊資料
        _eod.update(err=str(e), ts=time.time() - EOD_TTL + 60)
    finally:
        _eod["busy"] = False


def get_eod():
    with _eod_lock:
        if _eod["data"] is None and os.path.exists(EOD_FILE):
            try:
                with open(EOD_FILE, encoding="utf-8") as f:
                    _eod["data"] = json.load(f)
                _eod["ts"] = os.path.getmtime(EOD_FILE)
            except Exception:
                pass
        stale = time.time() - _eod["ts"] > EOD_TTL
        if _eod["data"] is None:
            _eod["busy"] = True
            _refresh_eod()
        elif stale and not _eod["busy"]:
            _eod["busy"] = True
            threading.Thread(target=_refresh_eod, daemon=True).start()
    if _eod["data"] is None:
        raise RuntimeError(_eod["err"] or "資料載入失敗")
    return _eod["data"]


# ---------- 即時報價 ----------
_live_cache = {}


def cached(key, ttl, fn):
    hit = _live_cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    val = fn()
    _live_cache[key] = (time.time(), val)
    return val


def mis(path, body):
    j = json.loads(http(MIS + path, body=body, timeout=20))
    if j.get("RtCode") != "0":
        raise RuntimeError(j.get("RtMsg") or "行情來源錯誤")
    return j["RtData"]


def num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return 0.0


def session_now():
    t = now_tpe()
    hm = t.hour * 60 + t.minute
    if 15 * 60 <= hm or hm < 5 * 60:
        return 1, "夜盤"
    if 5 * 60 <= hm < 8 * 60 + 45:
        return 1, "夜盤（已收盤）"
    if hm < 13 * 60 + 45:
        return 0, "日盤"
    return 0, "日盤（已收盤）"


def fetch_live(code, mt):
    base = {"SymbolType": "O", "KindID": "1", "CID": "TXO", "RowSize": "全部",
            "PageNo": "", "SortColumn": "", "AscDesc": "A"}
    ql = mis("getQuoteListOption", dict(base, MarketType=str(mt), ExpireMonth=code)).get("QuoteList") or []
    quotes = []
    for q in ql:
        last, bid, ask = num(q["CLastPrice"]), num(q["CBidPrice1"]), num(q["CAskPrice1"])
        vol = int(num(q["CTotalVolume"]))
        if not (last or bid or ask or vol):
            continue
        quotes.append([num(q["StrikePrice"]), q["CP"], last, bid, ask, vol, num(q["CRefPrice"])])
    fl = mis("getQuoteList", dict(base, MarketType=str(mt), SymbolType="F", CID="TXF",
                                  ExpireMonth="")).get("QuoteList") or []
    spot, futs = None, []
    for q in fl:
        item = {"name": q["DispCName"], "last": num(q["CLastPrice"]), "ref": num(q["CRefPrice"]),
                "high": num(q["CHighPrice"]), "low": num(q["CLowPrice"]), "open": num(q["COpenPrice"]),
                "vol": int(num(q["CTotalVolume"])), "time": q.get("CTime", "")}
        if q["SymbolID"].startswith("TXF-"):
            spot = item
        elif "/" not in q["SymbolID"] and item["last"]:
            futs.append(item)
    fut = max(futs, key=lambda x: x["vol"]) if futs else None
    return {"quotes": quotes, "fut": fut, "spot": spot if spot and spot["last"] else None}


def get_live(code):
    mt, label = session_now()
    data = cached((code, mt), LIVE_TTL, lambda: fetch_live(code, mt))
    if mt == 1 and not data["fut"]:
        mt, label = 0, "日盤（已收盤）"
        data = cached((code, mt), LIVE_TTL, lambda: fetch_live(code, mt))
    return dict(data, session=label, contract=code, ts=now_tpe().isoformat(timespec="seconds"))


# ---------- 台指期 K 線與即時成交 ----------
# 時間一律用「台北牆上時間當成 UTC」的秒數，前端圖表直接顯示即為台北時間。
def wall_ts(t):
    return calendar.timegm(t.timetuple())


def kbar_day(d):
    """某日曆日的近月台指期 1 分 K（FinMind）。已過去的日子存檔，不再重抓。"""
    f = os.path.join(KBAR_DIR, f"{d}.json")
    if os.path.exists(f):
        with open(f, encoding="utf-8") as fh:
            return json.load(fh)
    if d.weekday() == 6 or not os.environ.get("FINMIND_TOKEN"):
        return []
    rows = [r for r in finmind("TaiwanFuturesKBar", "TX", str(d)) if "/" not in r["contract_date"]]
    vol = {}
    for r in rows:
        vol[r["contract_date"]] = vol.get(r["contract_date"], 0) + r["volume"]
    bars = []
    if vol:
        near = max(vol, key=vol.get)
        for r in rows:
            if r["contract_date"] != near:
                continue
            hh, mm = int(r["minute"][:2]), int(r["minute"][3:5])
            bars.append([wall_ts(dt.datetime(d.year, d.month, d.day, hh, mm)),
                         r["open"], r["high"], r["low"], r["close"], r["volume"]])
        bars.sort()
    age = (now_tpe().date() - d).days
    if (bars and age >= 1) or age >= 3:
        with open(f, "w", encoding="utf-8") as fh:
            json.dump(bars, fh)
    return bars


def near_symbol():
    """期交所行情網的近月台指期代號（不含 -F/-M 盤別），例如 TXFL6。"""
    base = {"SymbolType": "F", "KindID": "1", "CID": "TXF", "RowSize": "全部", "PageNo": "",
            "SortColumn": "", "AscDesc": "A", "MarketType": "0", "ExpireMonth": ""}
    ql = [q for q in mis("getQuoteList", base).get("QuoteList") or []
          if "/" not in q["SymbolID"] and not q["SymbolID"].startswith("TXF-")]
    if not ql:
        raise RuntimeError("查無台指期合約")
    best = max(ql, key=lambda q: num(q["CTotalVolume"]))
    if not num(best["CTotalVolume"]):
        best = ql[0]
    return best["SymbolID"].rsplit("-", 1)[0]


def mis_bars(sym, mt):
    """期交所當盤 1 分 K。來源只有時分（且標的是該分鐘的結束時間），由現在往回推日期。"""
    ticks = mis("getChartData1M", {"SymbolID": sym + ("-M" if mt else "-F"), "MarketType": str(mt)}).get("Ticks") or []

    def valid(t):
        hm, wd = t.hour * 60 + t.minute, t.weekday()
        if mt == 0:
            return wd < 5 and 525 <= hm < 825
        return (wd < 5 and hm >= 900) or (1 <= wd <= 5 and hm < 300)

    cur = now_tpe().replace(tzinfo=None) + dt.timedelta(minutes=2)
    out = {}
    for T, o, h, l, c, v in reversed(ticks):
        m = (int(T[:2]) * 60 + int(T[2:4]) - 1) % 1440
        t = cur.replace(hour=m // 60, minute=m % 60, second=0, microsecond=0)
        if t > cur:
            t -= dt.timedelta(days=1)
        for _ in range(10):
            if valid(t):
                break
            t -= dt.timedelta(days=1)
        else:
            continue
        cur = t
        ts, o, h, l, c, v = wall_ts(t), num(o), num(h), num(l), num(c), int(num(v))
        b = out.get(ts)
        if b:  # 同一分鐘多筆（收盤集合競價）：往前合併
            b[1], b[2], b[3], b[5] = o, max(b[2], h), min(b[3], l), b[5] + v
        else:
            out[ts] = [ts, o, h, l, c, v]
    return sorted(out.values())


def build_kline():
    today = now_tpe().date()
    bars = {}

    def safe(d):
        try:
            return kbar_day(d)
        except Exception:
            return []

    with concurrent.futures.ThreadPoolExecutor(6) as ex:
        for lst in ex.map(safe, [today - dt.timedelta(days=i) for i in range(0, 11)]):
            for b in lst:
                bars[b[0]] = b
    sym, src = None, "FinMind"
    try:
        sym = near_symbol()
        for mt in (1, 0):
            for b in mis_bars(sym, mt):
                bars.setdefault(b[0], b)
        src = "FinMind＋期交所" if os.environ.get("FINMIND_TOKEN") else "期交所"
    except Exception:
        if not bars:
            raise
    return {"bars": [bars[k] for k in sorted(bars)], "symbol": sym, "source": src,
            "ts": now_tpe().isoformat(timespec="seconds")}


def fetch_tick():
    if os.environ.get("FINMIND_TOKEN"):
        try:
            rows = finmind_get(FINMIND_SNAP, {"data_id": "TXF"}, timeout=10)
            r = next((x for x in rows if x["futures_id"] == "TXFR1"), None) or max(rows, key=lambda x: x["total_volume"])
            t = dt.datetime.strptime(r["date"][:19], "%Y-%m-%d %H:%M:%S")
            return {"id": r["futures_id"], "last": r["close"], "open": r["open"], "high": r["high"], "low": r["low"],
                    "ref": round(r["close"] - r["change_price"], 2), "vol": r["total_volume"],
                    "bid": r["buy_price"], "ask": r["sell_price"],
                    "time": r["date"][:19], "t": wall_ts(t), "source": "FinMind 即時"}
        except Exception:
            pass
    mt, _ = session_now()
    base = {"SymbolType": "F", "KindID": "1", "CID": "TXF", "RowSize": "全部", "PageNo": "",
            "SortColumn": "", "AscDesc": "A", "MarketType": str(mt), "ExpireMonth": ""}
    ql = [q for q in mis("getQuoteList", base).get("QuoteList") or []
          if "/" not in q["SymbolID"] and not q["SymbolID"].startswith("TXF-") and num(q["CLastPrice"])]
    if not ql:
        raise RuntimeError("查無即時成交")
    q = max(ql, key=lambda x: num(x["CTotalVolume"]))
    d, c = q.get("CDate") or now_tpe().strftime("%Y%m%d"), (q.get("CTime") or "000000").ljust(6, "0")
    t = dt.datetime.strptime(d + c[:6], "%Y%m%d%H%M%S")
    return {"id": q["SymbolID"], "last": num(q["CLastPrice"]), "open": num(q["COpenPrice"]),
            "high": num(q["CHighPrice"]), "low": num(q["CLowPrice"]), "ref": num(q["CRefPrice"]),
            "vol": int(num(q["CTotalVolume"])), "bid": num(q.get("CBidPrice1")), "ask": num(q.get("CAskPrice1")),
            "time": str(t), "t": wall_ts(t), "source": "期交所行情"}


def wall_now():
    return wall_ts(now_tpe().replace(tzinfo=None))


# ---------- HTTP ----------
class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=WEB, **kw)

    def log_message(self, fmt, *args):
        if "/api/" in str(args[0] if args else ""):  # 404 時 args[0] 是狀態碼而非字串
            return
        super().log_message(fmt, *args)

    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        try:
            if u.path == "/healthz":
                return self.send_json({"ok": True})
            if u.path == "/api/eod":
                return self.send_json(get_eod())
            if u.path == "/api/kline":
                return self.send_json(cached("kline", 20, build_kline))
            if u.path == "/api/tick":
                return self.send_json(dict(cached("tick", 2, fetch_tick), now=wall_now()))
            if u.path == "/api/live":
                code = urllib.parse.parse_qs(u.query).get("contract", [""])[0]
                if code not in {c["code"] for c in get_eod()["contracts"]}:
                    return self.send_json({"error": "contract 參數錯誤"}, 400)
                return self.send_json(get_live(code))
        except Exception as e:
            return self.send_json({"error": str(e)}, 502)
        return super().do_GET()

    def end_headers(self):
        if not self.path.startswith("/api/"):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8765"))
    host = os.environ.get("HOST", "127.0.0.1")  # 上線時設 HOST=0.0.0.0
    print(f"期權羅盤已啟動：http://{host}:{port}", flush=True)
    ThreadingHTTPServer((host, port), Handler).serve_forever()
