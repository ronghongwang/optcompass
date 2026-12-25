#!/usr/bin/env python3
"""期權羅盤 — 台指選擇權籌碼分析系統（後端）

純標準函式庫，無需安裝套件：
    python3 server.py            # 預設 http://localhost:8765
    PORT=9000 python3 server.py

資料來源（皆為公開資料）：
  - 盤後未平倉 / 三大法人：FinMind 開放資料 API（資料源自臺灣期貨交易所）
  - 即時報價（台指期、選擇權，含夜盤；加權指數）與台指期分 K：FinMind（需 FINMIND_TOKEN，贊助方案）；
    無 token 或 FinMind 沒有當盤資料時退回臺灣期貨交易所行情資訊網
環境變數 FINMIND_TOKEN：可寫在專案根目錄的 .env（不進版控）。
"""
import calendar
import concurrent.futures
import datetime as dt
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import analytics
import market
import qfr
import space
import tracker

ROOT = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(ROOT, "web")
DATA = os.environ.get("DATA_DIR") or os.path.join(ROOT, "data")
KBAR_DIR = os.path.join(DATA, "kbar")
FLOW_DIR = os.path.join(DATA, "flow")
LIVE_DIR = os.path.join(DATA, "kbar_live")
os.makedirs(KBAR_DIR, exist_ok=True)
SNAP_DIR = os.path.join(DATA, "kbar_snap")
os.makedirs(LIVE_DIR, exist_ok=True)
os.makedirs(SNAP_DIR, exist_ok=True)
os.makedirs(FLOW_DIR, exist_ok=True)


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
FINMIND_OPT = "https://api.finmindtrade.com/api/v4/taiwan_options_snapshot"
FINMIND_STOCK = "https://api.finmindtrade.com/api/v4/taiwan_stock_tick_snapshot"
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
        # 標頭含金鑰：從標準輸入傳給 curl，不放進指令列；失敗訊息也不能帶出指令內容，因為會回傳給網頁
        cmd = ["curl", "-s", "--fail", "-m", str(timeout), "-H", "@-", url]
        if data is not None:
            cmd += ["--data-binary", data.decode()]
        try:
            r = subprocess.run(cmd, input="".join(f"{k}: {v}\n" for k, v in headers.items()).encode(), capture_output=True)
        except OSError:  # 主機沒有 curl（例如 Vercel）
            raise RuntimeError(f"連線失敗：{urllib.parse.urlsplit(url).hostname}") from None
        if r.returncode:
            raise RuntimeError(f"連線失敗：{urllib.parse.urlsplit(url).hostname}（curl {r.returncode}）") from None
        return r.stdout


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
expiry_of = market.expiry      # 最後結算日，遇休市順延


def contract_label(code):
    suf = code[6:]
    kind = "月選" if not suf else ("週三選" if suf[0] == "W" else "週五選")
    e = expiry_of(code)
    return f"{kind} {e.month}/{e.day} 結算"


# ---------- 盤後資料 ----------
def build_eod():
    today = now_tpe().date()
    rows = []
    for back in (8, 16, 24):          # 春節連假可能超過兩週才有兩個交易日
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
    fut, night = {}, None
    for r in finmind("TaiwanFuturesDaily", "TX", start45):
        if "/" in r["contract_date"]:
            continue
        if r["trading_session"] != "position":      # 夜盤整盤的開高低收，日期是所屬交易日；分 K 還沒入庫時用來補高低點
            if r["volume"] and (night is None or (r["date"], r["volume"]) > (night["date"], night["v"])):
                night = {"date": r["date"], "o": r["open"], "h": r["max"], "l": r["min"], "c": r["close"], "v": r["volume"]}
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
        "fut": [fut[k] for k in sorted(fut)], "night": night,
        "inst_fut": [inst_fut[k] for k in sorted(inst_fut)],
        "inst_opt": [inst_opt[k] for k in sorted(inst_opt)],
    }


CAL_FILE, CAL_TTL = os.path.join(DATA, "trading_days.json"), 6 * 3600
_cal = {"ts": 0.0}


def load_calendar():
    days = _read_json(CAL_FILE)
    if isinstance(days, list):
        market.update(days)


def sync_calendar():
    """用 FinMind 的交易日清單（含已公布的未來年度）更新休市日；失敗就沿用上次存檔或內建清單。"""
    if time.time() - _cal["ts"] < CAL_TTL:
        return
    try:
        days = sorted(r["date"] for r in finmind_get(FINMIND, {"dataset": "TaiwanStockTradingDate",
                                                             "start_date": str(now_tpe().date() - dt.timedelta(days=400))}))
        if market.update(days):
            _write_json(CAL_FILE, days)
            _cal["ts"] = time.time()
    except Exception:
        _cal["ts"] = time.time() - CAL_TTL + 600        # 10 分鐘後再試


def relabel(eod):
    """依目前的休市日曆重算各合約結算日：存檔的盤後資料可能是日曆更新之前產生的。"""
    for c in eod["contracts"]:
        c["expiry"], c["label"] = str(expiry_of(c["code"])), contract_label(c["code"])
    eod["contracts"].sort(key=lambda c: (c["expiry"], c["code"]))
    lo = str(now_tpe().date() - dt.timedelta(days=400))
    return dict(eod, closed=sorted(str(d) for d in market.closed if str(d) >= lo))


_eod = {"data": None, "ts": 0, "busy": False, "err": None}
_eod_lock = threading.Lock()
EOD_FILE = os.path.join(DATA, "eod.json")


def _refresh_eod():
    sync_calendar()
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
    """(盤別, 說明)：0 日盤、1 夜盤。沒有交易時是最近開過的那一盤。"""
    t = now_tpe().replace(tzinfo=None)
    s = market.last_session(t)
    label = "日盤" if s == "day" else "夜盤"
    if not market.session(t):
        label += "（已收盤）" if market.is_open(t.date()) else "（已收盤，今日休市）"
    return (0 if s == "day" else 1), label


def market_now():
    """給前端的市場狀態：是否交易中、下一次開盤、目前歸屬的交易日。時間為牆上秒數。"""
    t = now_tpe().replace(tzinfo=None)
    return {"open": market.session(t) is not None, "holiday": not market.is_open(t.date()),
            "next": wall_ts(market.next_start(t)), "tdate": str(market.trade_date(t))}


# FinMind 選擇權快照的代號：商品（3 碼）＋履約價＋月份字母（A–L 買權、M–X 賣權）＋西元年末碼。
# 週三到期 TX1、TX2、TX4、TX5；週五到期 TXU、TXV、TXX、TXY、TXZ（第 1～5 個週五）；月選 TXO
OPT_ID = re.compile(r"(TX\w)(\d+)([A-X])(\d)")
FRI = "UVXYZ"


def opt_key(sid):
    """TXY39000L6 → ("TXY", 12, "6", 39000.0, "C")；認不得的代號回傳 None。"""
    m = OPT_ID.fullmatch(sid)
    if not m:
        return None
    n = ord(m[3]) - 65
    return m[1], n % 12 + 1, m[4], float(m[2]), "C" if n < 12 else "P"


def opt_series(code):
    """202612F4 → ("TXY", 12, "6")，對應 opt_key 的前三項。"""
    suf = code[6:]
    prod = "TXO" if not suf else "TX" + (suf[1] if suf[0] == "W" else FRI[int(suf[1]) - 1])
    return prod, int(code[4:6]), code[3]


def snap_quotes(rows, code, span):
    """選擇權快照 → 報價列。只收 span 這一盤有成交的合約：沒成交的列會留著前一盤的舊價，開盤前另有全為 0 的空列。"""
    want, (a, b) = opt_series(code), (str(x) for x in span)
    out = []
    for r in rows:
        key = opt_key(r["options_id"])
        if key and key[:3] == want and r["total_volume"] and a <= r["date"][:19] <= b:
            out.append([key[3], key[4], r["close"], r["buy_price"], r["sell_price"], r["total_volume"],
                        round(r["close"] - r["change_price"], 2)])
    return sorted(out)


def fetch_index():
    """加權指數最新值；取不到時回傳 None，不影響選擇權報價。"""
    try:
        r = finmind_get(FINMIND_STOCK, {"data_id": "001"}, timeout=8)[0]
        t = dt.datetime.strptime(r["date"][:19], "%Y-%m-%d %H:%M:%S")
        return {"name": "加權指數", "last": r["close"], "ref": round(r["close"] - r["change_price"], 2), "high": r["high"],
                "low": r["low"], "open": r["open"], "vol": r["total_volume"], "time": str(t), "t": wall_ts(t)}
    except Exception:
        return None


def finmind_live(code, mt):
    span = market.session_span(now_tpe().replace(tzinfo=None), "night" if mt else "day")
    with concurrent.futures.ThreadPoolExecutor(3) as ex:
        opt = ex.submit(cached, "opt_snap", 5, lambda: finmind_get(FINMIND_OPT, {}, timeout=15))
        idx = ex.submit(cached, "index", 10, fetch_index)
        fut = ex.submit(finmind_tick)
        rows, spot, tk = opt.result(), idx.result(), fut.result()
    ok = wall_ts(span[0]) <= tk["t"] <= wall_ts(span[1])
    return {"quotes": snap_quotes(rows, code, span), "spot": spot, "source": "即時快照",
            "fut": {"name": "台指期近月", **{k: tk[k] for k in ("last", "ref", "high", "low", "open", "vol", "time")}} if ok else None}


def fetch_live(code, mt):
    """選擇權鏈與台指期報價：FinMind 優先；連不上或沒有這一盤的資料時改用期交所行情。"""
    data = None
    if os.environ.get("FINMIND_TOKEN"):
        try:
            data = finmind_live(code, mt)
            if data["fut"]:
                return data
        except Exception:
            pass
    try:
        return mis_live(code, mt)
    except Exception:
        if data:      # FinMind 有回應，只是這一盤還沒有成交
            return data
        raise


def mis_live(code, mt):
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
    return {"quotes": quotes, "fut": fut, "spot": spot if spot and spot["last"] else None, "source": "期交所行情"}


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


def front_month(ts):
    """牆上時間 ts 的近月台指期月份：最近一個還沒結算的月份，結算日的夜盤（15:00）起換到下個月。

    不用成交量挑：結算日前後兩個月份的量很接近，會在同一個交易日中途換合約，把月份價差誤當成漲跌。
    """
    t = dt.datetime.fromtimestamp(ts, dt.timezone.utc)
    d = t.date() + dt.timedelta(days=int(t.hour * 60 + t.minute >= 870))
    y, m = d.year, d.month
    if expiry_of(f"{y}{m:02d}") < d:
        y, m = (y, m + 1) if m < 12 else (y + 1, 1)
    return f"{y}{m:02d}"


def near_rows(rows, ts_of):
    """只留近月合約的列；日盤與夜盤分開看。近月＝還有成交的最近月份，結算日因連假順延也不會認錯。"""
    seg = {}
    for r in rows:
        if len(r["contract_date"]) == 6 and r["volume"]:      # 排除價差與週契約
            ts = ts_of(r)
            seg.setdefault(ts % 86400 // 60 >= 870, []).append((ts, r))
    out = []
    for lst in seg.values():
        near = min(r["contract_date"] for _, r in lst)
        out += [(ts, r) for ts, r in lst if r["contract_date"] == near]
    return out


def _finmind_kbars(d):
    base = calendar.timegm(d.timetuple())
    rows = near_rows(finmind("TaiwanFuturesKBar", "TX", str(d)),
                     lambda r: base + int(r["minute"][:2]) * 3600 + int(r["minute"][3:5]) * 60)
    return sorted([ts, r["open"], r["high"], r["low"], r["close"], r["volume"]] for ts, r in rows)


def _finmind_tick_bars(d):
    """由 FinMind 期貨逐筆成交聚合出近月 1 分 K（與 TaiwanFuturesKBar 的開高低收量一致，但早一兩天入庫）。"""
    base, out = calendar.timegm(d.timetuple()), {}
    rows = near_rows(finmind("TaiwanFuturesTick", "TX", str(d)),
                     lambda r: base + int(r["date"][11:13]) * 3600 + int(r["date"][14:16]) * 60)
    for r in sorted((r for _, r in rows), key=lambda r: r["date"]):
        x, px, v = r["date"], r["price"], r["volume"]
        hm = int(x[11:13]) * 60 + int(x[14:16])
        if hm in (300, 825):  # 05:00、13:45 的收盤集合競價：併入最後一分鐘
            hm -= 1
        ts = base + hm * 60
        b = out.get(ts)
        if b:
            b[2], b[3], b[4], b[5] = max(b[2], px), min(b[3], px), px, b[5] + v
        else:
            out[ts] = [ts, px, px, px, px, v]
    return [out[k] for k in sorted(out)]


# ---------- 分 K 回補 ----------
# FinMind 的分 K（尤其夜盤）常晚一兩天才補齊，期交所行情只留「當盤」與「上一盤」，且雲端主機不一定連得到。
# 同一分鐘依可信度取用：FinMind 分 K ＞ FinMind 逐筆聚合 ＞ 期交所當盤分 K ＞ 即時快照累積。
#   (1) 日檔要「收到該日最後一段」才定案，未完整前持續重抓 FinMind 分 K 與逐筆（收盤後數小時內就有）；
#   (2) 期交所的當盤分 K 一拿到就依日曆日落地存檔（kbar_live），不會因換盤而消失；
#   (3) 盤中由背景執行緒把即時快照累積成分 K（kbar_snap），連不到期交所時當盤也有資料。
_kbar_ok = set()    # 已定案的日子（本次啟動內不再檢查）
_kbar_try = {}      # 未定案的日子 → (上次抓取時間, FinMind 分 K＋逐筆聚合)
_tick_try = {}      # 未定案的日子 → (上次抓取時間, 逐筆聚合的分 K)
_live_lock = threading.Lock()


def _read_json(f):
    try:
        with open(f, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _write_json(f, obj):
    tmp = f"{f}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)
    os.replace(tmp, f)


def _day_complete(d, bars):
    """該日曆日的分 K 是否已收到最後一段：交易日到夜盤 23:59，休市日只有前一晚夜盤的後半（到 05:00）。"""
    if not bars:
        return False
    hm = (bars[-1][0] - calendar.timegm(d.timetuple())) // 60
    return hm >= (1410 if market.is_open(d) else 270)


def _layer(*layers):
    """依序疊合多組分 K，同一分鐘以後面的為準。"""
    m = {}
    for lst in layers:
        m.update((b[0], b) for b in lst or [])
    return [m[k] for k in sorted(m)]


def save_live(bars, folder=None):
    """把分 K 依日曆日併入落地檔（預設 kbar_live：期交所當盤分 K）。"""
    folder = folder or LIVE_DIR
    by = {}
    for b in bars:
        by.setdefault(dt.datetime.fromtimestamp(b[0], dt.timezone.utc).date(), []).append(b)
    with _live_lock:
        for d, lst in by.items():
            f = os.path.join(folder, f"{d}.json")
            old = _read_json(f) or []
            merged = _layer(old, lst)
            if merged != old:
                _write_json(f, merged)


def record_live():
    """抓期交所夜盤、日盤的當盤分 K 並落地；由背景採集器定時呼叫，也供 K 線端點使用。"""
    listed, now = futures_symbols(), wall_now()
    day, hm, out, used = now // 86400 * 86400, now % 86400 // 60, [], {}
    # 行情網給的是「最近一盤」：日盤、夜盤各自用那一盤開盤當時的近月，結算日傍晚才不會拿下個月蓋掉日盤
    for mt, start in ((1, 900), (0, 525)):
        code = front_month((day if hm >= start else day - 86400) + start * 60)
        sym = f"TXF{'ABCDEFGHIJKL'[int(code[4:]) - 1]}{code[3]}"
        if sym in listed or not used:
            used[mt] = sym if sym in listed else listed[0]
            out += mis_bars(used[mt], mt)
    save_live(out)
    return used.get(session_now()[0]) or used[1], out


def _finmind_day(d, age):
    """FinMind 該日的分 K；未齊時用逐筆聚合補上。未定案的日子有節流：分 K 當日 20 秒、過去日 10 分鐘。"""
    hit = _kbar_try.get(d)
    if hit and time.time() - hit[0] < (20 if age <= 0 else 600):
        return hit[1]
    try:
        bars = _finmind_kbars(d)
    except Exception:
        bars = []
    if not _day_complete(d, bars) and age <= 7:
        th = _tick_try.get(d)
        if not th or time.time() - th[0] >= (300 if age <= 0 else 600):  # 逐筆檔較大，當日 5 分鐘抓一次
            try:
                tb = _finmind_tick_bars(d)
            except Exception:
                tb = th[1] if th else []
            th = _tick_try[d] = (time.time(), tb)
        bars = _layer(th[1], bars)
    if hit and len(hit[1]) > len(bars):  # 這次抓取失敗或變少：沿用上次的
        bars = hit[1]
    _kbar_try[d] = (time.time(), bars)
    return bars


def kbar_day(d):
    """某日曆日的近月台指期 1 分 K：FinMind 為主，未齊的分鐘用落地檔補。完整後才定案存檔。"""
    f = os.path.join(KBAR_DIR, f"{d}.json")
    saved = _read_json(f) if os.path.exists(f) else None
    if saved is not None and (d in _kbar_ok or _day_complete(d, saved)):
        return saved
    age = (now_tpe().date() - d).days
    bars = saved or []
    if (market.is_open(d) or market.is_open(d - dt.timedelta(days=1))) and os.environ.get("FINMIND_TOKEN"):
        fresh = _finmind_day(d, age)
        if len(fresh) >= len(bars):
            bars = fresh
    final = age >= 1 and (_day_complete(d, bars) or age >= 4)
    local = [os.path.join(x, f"{d}.json") for x in (SNAP_DIR, LIVE_DIR)]
    merged = bars if _day_complete(d, bars) else _layer(*(_read_json(x) for x in local), bars)
    if final:  # 定案：FinMind 已完整，或等了 4 天仍不齊（連假前無夜盤等），連同落地檔一起存
        if merged != saved:
            _write_json(f, merged)
        _kbar_ok.add(d)
        _kbar_try.pop(d, None)
        _tick_try.pop(d, None)
        for x in local:
            if os.path.exists(x):
                os.remove(x)
    elif age >= 1 and bars and bars != saved:
        _write_json(f, bars)  # 未定案：先存 FinMind 目前有的，之後持續回補
    return merged


def futures_symbols():
    """期交所行情網上市中的台指期代號（不含 -F/-M 盤別，例如 TXFL6），成交量大的在前。"""
    base = {"SymbolType": "F", "KindID": "1", "CID": "TXF", "RowSize": "全部", "PageNo": "",
            "SortColumn": "", "AscDesc": "A", "MarketType": "0", "ExpireMonth": ""}
    ql = [q for q in mis("getQuoteList", base).get("QuoteList") or []
          if "/" not in q["SymbolID"] and not q["SymbolID"].startswith("TXF-")]
    if not ql:
        raise RuntimeError("查無台指期合約")
    ql.sort(key=lambda q: -num(q["CTotalVolume"]))
    return [q["SymbolID"].rsplit("-", 1)[0] for q in ql]


def mis_bars(sym, mt, suffix=("-F", "-M")):
    """期交所當盤 1 分 K。來源只有時分（且標的是該分鐘的結束時間），由現在往回推日期。"""
    ticks = mis("getChartData1M", {"SymbolID": sym + suffix[mt], "MarketType": str(mt)}).get("Ticks") or []

    def valid(t):
        return market.session(t) == ("night" if mt else "day")

    cur = now_tpe().replace(tzinfo=None) + dt.timedelta(minutes=2)
    out = {}
    for T, o, h, l, c, v in reversed(ticks):
        m = (int(T[:2]) * 60 + int(T[2:4]) - 1) % 1440
        t = cur.replace(hour=m // 60, minute=m % 60, second=0, microsecond=0)
        if t > cur:
            t -= dt.timedelta(days=1)
        for _ in range(20):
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
    sym, src = None, "歷史資料"
    try:
        sym, live = record_live()
        for b in live:
            bars.setdefault(b[0], b)
        src = "歷史資料＋期交所" if os.environ.get("FINMIND_TOKEN") else "期交所"
    except Exception:
        if not bars:
            raise
    return {"bars": [bars[k] for k in sorted(bars)], "symbol": sym, "source": src,
            "ts": now_tpe().isoformat(timespec="seconds")}


def build_kline_before(before):
    """比 before（牆上秒數）更早的 1 分 K，一次往前 12 個日曆日；圖表往左捲動時分段載入。"""
    end = dt.datetime.fromtimestamp(before, dt.timezone.utc).date()
    bars = {}

    def safe(d):
        try:
            return kbar_day(d)
        except Exception:
            return []

    with concurrent.futures.ThreadPoolExecutor(6) as ex:
        for lst in ex.map(safe, [end - dt.timedelta(days=i) for i in range(0, 13)]):
            for b in lst:
                if b[0] < before:
                    bars[b[0]] = b
    return {"bars": [bars[k] for k in sorted(bars)], "more": bool(os.environ.get("FINMIND_TOKEN")) and
            (now_tpe().date() - end).days < analytics.HIST_DAYS}


def finmind_tick():
    rows = finmind_get(FINMIND_SNAP, {"data_id": "TXF"}, timeout=10)
    r = next((x for x in rows if x["futures_id"] == "TXFR1"), None) or max(rows, key=lambda x: x["total_volume"])
    t = dt.datetime.strptime(r["date"][:19], "%Y-%m-%d %H:%M:%S")
    return {"id": r["futures_id"], "last": r["close"], "open": r["open"], "high": r["high"], "low": r["low"],
            "ref": round(r["close"] - r["change_price"], 2), "vol": r["total_volume"],
            "bid": r["buy_price"], "ask": r["sell_price"],
            "time": r["date"][:19], "t": wall_ts(t), "source": "即時快照"}


def fetch_tick():
    if os.environ.get("FINMIND_TOKEN"):
        try:
            return finmind_tick()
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


# ---------- 即時快照累積成分 K ----------
_snap = {"id": None, "vol": 0, "t": 0, "pending": {}, "saved": 0}


def snap_once():
    """把最新一筆即時成交併入當分鐘的 K；每 10 秒或換分鐘時寫入 kbar_snap。"""
    tk = cached("tick", 2, fetch_tick)
    t, S = tk["t"], _snap
    if wall_now() - t > 180 or t <= S["t"] or not tk["last"]:
        return  # 不在盤中，或沒有新成交
    # 成交量取累計量的差；剛啟動或中斷超過 2 分鐘時差額不屬於這一分鐘，不計
    dv = tk["vol"] - S["vol"] if S["id"] == tk["id"] and t - S["t"] <= 120 and tk["vol"] >= S["vol"] else 0
    S.update(id=tk["id"], vol=tk["vol"], t=t)
    m, px = t // 60 * 60, tk["last"]
    if m % 86400 // 60 in (300, 825):  # 收盤集合競價：併入最後一分鐘
        m -= 60
    b = S["pending"].get(m)
    if b:
        b[2], b[3], b[4], b[5] = max(b[2], px), min(b[3], px), px, b[5] + dv
    else:
        S["pending"][m] = [m, px, px, px, px, dv]
    if len(S["pending"]) > 1 or time.time() - S["saved"] >= 10:
        save_live(list(S["pending"].values()), SNAP_DIR)
        S["pending"] = {m: S["pending"][m]}
        S["saved"] = time.time()


def snap_loop():
    while True:
        wait = 30
        try:
            if analytics.in_session():
                wait = 5
                snap_once()
        except Exception:
            pass
        time.sleep(wait)


# ---------- 單一履約價：權利金分 K、主動買賣力道、未平倉逐日 ----------
# 分 K 列格式：[ts, 開, 高, 低, 收, 量, 主動買量, 主動賣量]
# 逐筆資料沒有內外盤欄位（量為雙邊合計），以「成交價比上一筆高＝主動買、低＝主動賣、平盤沿用前一筆方向」推估。
_flow_lock = threading.Lock()
_flow_mem = {}


def agg_ticks(rows):
    rows.sort(key=lambda r: r["date"])
    out, state, base = {}, {}, {}
    for r in rows:
        s = r["date"]
        b = base.get(s[:10])
        if b is None:
            b = base[s[:10]] = calendar.timegm(time.strptime(s[:10], "%Y-%m-%d"))
        ts = b + int(s[11:13]) * 3600 + int(s[14:16]) * 60
        code, key = r["contract_date"], f"{int(r['ExercisePrice'])}{r['PutCall'][:1].upper()}"
        p, v = r["price"], r["volume"]
        st = state.setdefault((code, key), [None, 0])
        if st[0] is not None and p != st[0]:
            st[1] = 1 if p > st[0] else -1
        st[0] = p
        buy, sell = (v if st[1] > 0 else 0), (v if st[1] < 0 else 0)
        ser = out.setdefault(code, {}).setdefault(key, [])
        if ser and ser[-1][0] == ts:
            x = ser[-1]
            x[2], x[3], x[4] = max(x[2], p), min(x[3], p), p
            x[5] += v
            x[6] += buy
            x[7] += sell
        else:
            ser.append([ts, p, p, p, p, v, buy, sell])
    for sers in out.values():  # 逐筆檔的量是買＋賣雙邊合計，折半才等於成交口數
        for ser in sers.values():
            for x in ser:
                for i in (5, 6, 7):
                    x[i] = x[i] // 2 if x[i] % 2 == 0 else x[i] / 2
    return out


def flow_day(d, code, key, fetch=True):
    """某日曆日、某合約某履約價（如 40250C）的逐筆彙總分 K。整日算完後依合約分檔存放，之後只讀檔。

    fetch=False：只讀手邊已有的，需要下載（每天約 10 秒）時回傳 None。"""
    dirp = os.path.join(FLOW_DIR, str(d))

    def from_disk():
        f = os.path.join(dirp, code + ".json")
        if not os.path.exists(f):
            return []
        with open(f, encoding="utf-8") as fh:
            return json.load(fh).get(key, [])

    done = os.path.join(dirp, "_done")
    if os.path.exists(done):
        return from_disk()
    if d.weekday() == 6 or not os.environ.get("FINMIND_TOKEN"):
        return []
    if not fetch:
        hit = _flow_mem.get(d)
        return hit[1].get(code, {}).get(key, []) if hit and time.time() - hit[0] < 600 else None
    with _flow_lock:  # 一次只彙總一天，避免同時載入多日逐筆吃光記憶體
        if os.path.exists(done):
            return from_disk()
        hit = _flow_mem.get(d)
        if hit and time.time() - hit[0] < 600:
            return hit[1].get(code, {}).get(key, [])
        ok = True
        try:
            agg = agg_ticks(finmind("TaiwanOptionTick", "TXO", str(d)))
        except Exception:
            agg, ok = {}, False
        age = (now_tpe().date() - d).days
        if (agg and age >= 1) or (ok and age >= 3):  # 下載失敗不能當成「當天沒有成交」存檔
            os.makedirs(dirp, exist_ok=True)
            for c, ser in agg.items():
                with open(os.path.join(dirp, c + ".json"), "w", encoding="utf-8") as fh:
                    json.dump(ser, fh, separators=(",", ":"))
            open(done, "w").close()
            _flow_mem.pop(d, None)
        else:
            for x in [x for x, v in _flow_mem.items() if time.time() - v[0] >= 600]:
                del _flow_mem[x]
            _flow_mem[d] = (time.time(), agg)
        return agg.get(code, {}).get(key, [])


def opt_symbols(code):
    """(履約價, C/P) → 期交所行情網代號（不含 -O/-N 盤別）。"""
    base = {"SymbolType": "O", "KindID": "1", "CID": "TXO", "RowSize": "全部", "PageNo": "",
            "SortColumn": "", "AscDesc": "A", "ExpireMonth": code}
    for mt in (0, 1):
        ql = mis("getQuoteListOption", dict(base, MarketType=str(mt))).get("QuoteList") or []
        if ql:
            return {f"{int(num(q['StrikePrice']))}{q['CP']}": q["SymbolID"].rsplit("-", 1)[0] for q in ql}
    return {}


def build_oi_hist():
    """各合約各履約價的盤後未平倉逐日序列：{合約: {40250C: [[日期, 未平倉, 成交量, 結算價], …]}}"""
    start = str(now_tpe().date() - dt.timedelta(days=45))
    out = {}
    if analytics._db:                      # 歷史庫已有同一份資料，不必重新下載 45 天
        for d, c, k, cp, oi, vol, px in analytics.q("select date,code,k,cp,oi,vol,px from oi where date>=? order by date", (start,)):
            out.setdefault(c, {}).setdefault(f"{int(k)}{cp}", []).append([d, oi, vol, px])
        if out:
            return out
    for r in finmind("TaiwanOptionDaily", "TXO", start):
        if r["trading_session"] != "position":
            continue
        key = f"{int(r['strike_price'])}{'C' if r['call_put'] == 'call' else 'P'}"
        out.setdefault(r["contract_date"], {}).setdefault(key, []).append(
            [r["date"], r["open_interest"], r["volume"], r["settlement_price"] or r["close"]])
    for ser in out.values():
        for lst in ser.values():
            lst.sort()
    return out


def build_strike(code, k, fill=False):
    """逐筆還沒下載的日子先略過，數量放在 pending；網頁再用 fill=True 一次補一天，從最近的日子補起。"""
    today = now_tpe().date()
    days = [today - dt.timedelta(days=i) for i in range(5, -1, -1)]
    try:
        syms = cached(("optsym", code), 3600, lambda: opt_symbols(code))
    except Exception:
        syms = {}
    try:
        hist = cached("oihist", EOD_TTL, build_oi_hist).get(code, {})
    except Exception:
        hist = {}
    missing = [d for d in days if flow_day(d, code, f"{k}C", False) is None]
    if fill and missing:
        flow_day(missing.pop(), code, f"{k}C")
    bars, live_from = {}, None
    for cp in "CP":
        key = f"{k}{cp}"
        ser = {}
        for d in days:
            for b in flow_day(d, code, key, False) or []:
                ser[b[0]] = b
        last_tick = max(ser) if ser else 0
        sym = syms.get(key)
        if sym:  # 逐筆尚未涵蓋的時段（當盤）用期交所 1 分 K 補上，方向以分 K 收盤價漲跌推估
            live = {}
            for mt in (1, 0):
                try:
                    for b in mis_bars(sym, mt, ("-O", "-N")):
                        if b[0] > last_tick and b[5]:
                            live[b[0]] = b
                except Exception:
                    pass
            prev, way = (ser[last_tick][4] if ser else None), 0
            for ts in sorted(live):
                b = live[ts]
                ref = b[4] - prev if prev is not None and b[4] != prev else b[4] - b[1]
                if ref:
                    way = 1 if ref > 0 else -1
                prev = b[4]
                ser[ts] = b + [b[5] if way > 0 else 0, b[5] if way < 0 else 0]
            if live and (live_from is None or min(live) < live_from):
                live_from = min(live)
        bars[cp] = [ser[t] for t in sorted(ser)]
    return {"contract": code, "k": k, "bars": bars, "live_from": live_from, "pending": len(missing),
            "oi": {cp: hist.get(f"{k}{cp}", []) for cp in "CP"},
            "tick": bool(os.environ.get("FINMIND_TOKEN")), "ts": now_tpe().isoformat(timespec="seconds")}



# ---------- 今日空間：剩餘幅度與各價位觸及機率（核心計算在 space.py） ----------
def space_inputs(eod, bars, tick, t):
    """整理模型需要的輸入：最新價、本交易日高低點、隱含波動。t：牆上時間（datetime）。"""
    n, m, start = space.clock(t)
    t0, last = wall_ts(start), eod["fut"][-1]
    asof = dt.date.fromisoformat(eod["asof"])
    F0 = next((f["c"] for f in reversed(eod["fut"]) if f["date"] == eod["asof"]), last["c"])
    seen = [(calendar.timegm(dt.date.fromisoformat(last["date"]).timetuple()) + 825 * 60, last["c"])]
    today = [b for b in bars if b[0] >= t0]
    hi, lo = [b[2] for b in today], [b[3] for b in today]
    if bars:
        seen.append((bars[-1][0] + 59, bars[-1][4]))
    night = eod.get("night")
    if night and night["date"] == str(n):
        hi, lo = hi + [night["h"]], lo + [night["l"]]
        seen.append((t0 + space.NIGHT_END * 60 - 60, night["c"]))
    if tick and tick["last"]:
        seen.append((tick["t"], tick["last"]))
        if tick["t"] >= t0:                         # 快照的高低點屬於它所在的那一盤
            hi, lo = hi + [tick["high"], tick["last"]], lo + [x for x in (tick["low"], tick["last"]) if x]
    at, F = max(seen, key=lambda x: x[0])
    chain = {c["code"]: [q for v in c["strikes"] for q in ((v[0], True, v[4], v[3]), (v[0], False, v[8], v[7]))]
             for c in eod["contracts"]}
    prev = n - dt.timedelta(days=1)
    while not market.is_open(prev):
        prev -= dt.timedelta(days=1)
    return {"tdate": str(n), "m": m, "F": F, "t": at, "hi": max(hi) if hi else None, "lo": min(lo) if lo else None,
            "iv": space.atm_iv(F0, asof, chain), "iv_date": eod["asof"], "iv_old": asof < prev, "gap": (n - prev).days}


def build_space():
    bars = cached("kline", 20, build_kline)["bars"]
    try:
        tick = cached("tick", 2, fetch_tick)
    except Exception:
        tick = None
    x = space_inputs(get_eod(), bars, tick, now_tpe().replace(tzinfo=None))
    if not x["iv"]:
        raise RuntimeError("選擇權報價不足，無法估計波動")
    # 夜盤還沒開就沒有已走幅度；用很小的下限，與估計模型時一致
    sofar = (x["hi"] - x["lo"]) / x["F"] if x["hi"] is not None else 0
    md = space.model()
    return dict(x, est=space.estimate(x["m"], x["F"], x["iv"], sofar, x["gap"]), mkt=market_now(),
                model={k: md[k] for k in ("from", "to", "days", "test_from", "test_days", "calibration", "error", "cover", "wash")})


# ---------- 盤前交接卡：夜盤走勢、法人夜盤買賣、今天是否結算 ----------
def night_summary(eod, bars, tick, n, start):
    """交易日 n 的夜盤開高低收與漲跌。start：夜盤開始的牆上時間。還沒有成交時回傳 None。"""
    t0 = wall_ts(start)
    t1, prev = t0 + space.NIGHT_END * 60, start.date()
    b = [x for x in bars if t0 <= x[0] <= t1]
    o, h, l, c, at = (b[0][1], [x[2] for x in b], [x[3] for x in b], b[-1][4], b[-1][0] + 60) if b else (None, [], [], None, 0)
    day = eod.get("night")
    if day and day["date"] == str(n):                 # 整盤的正式數字，分 K 缺漏時也以它為準
        o, h, l, c, at = day["o"], h + [day["h"]], l + [day["l"]], day["c"], t1
    elif tick and tick["last"] and t0 <= tick["t"] <= t1:
        o, h, l = o or tick.get("open") or None, h + [tick["high"], tick["last"]], l + [x for x in (tick["low"], tick["last"]) if x]
        if tick["t"] >= at - 60:
            c, at = tick["last"], tick["t"]
    if c is None:
        return None
    # 月結算日的夜盤已換到下個月合約，和前一日收盤不是同一個合約，改和夜盤開盤價比
    rolled = market.expiry(f"{prev:%Y%m}") == prev
    base = o if rolled else next((f["c"] for f in reversed(eod["fut"]) if f["date"] <= str(prev)), None)
    return {"o": o, "h": max(h), "l": min(l), "c": c, "t": min(at, t1), "base": base, "rolled": rolled, "done": at >= t1 - 120}


def night_inst():
    """三大法人夜盤台指期淨買賣（口），由舊到新；日期是所屬交易日。"""
    start = str(now_tpe().date() - dt.timedelta(days=100))
    out = {}
    for r in finmind("TaiwanFuturesInstitutionalInvestorsAfterHours", "TX", start):
        who = {"外資": "foreign", "投信": "trust", "自營商": "dealer"}.get(r["institutional_investors"][:3].rstrip("及"))
        if who:
            out.setdefault(r["date"], {"date": r["date"]})[who] = r["long_deal_volume"] - r["short_deal_volume"]
    return [out[d] for d in sorted(out)]


def handoff_calc(eod, bars, tick, inst, move, t):
    n, m, start = space.clock(t)
    night, x = night_summary(eod, bars, tick, n, start), space_inputs(eod, bars, tick, t)
    if night and x["iv"]:                             # 夜盤振幅和歷史夜盤比，先除以隱含波動，避免高波動時期每天都算「大」
        qs = min(space.model()["points"], key=lambda p: abs(p["m"] - space.NIGHT_END))["so"]
        z = (night["h"] - night["l"]) / night["c"] / (x["iv"] / 252 ** .5)
        night["pct"] = sum(z > v for v in qs) * 10 + 5 if night["done"] else None
    exps = sorted((c["expiry"], c["code"]) for c in eod["contracts"] if c["expiry"] >= str(n))
    last = inst[-1] if inst else None
    if last and last.get("foreign") is not None:
        a = [abs(r["foreign"]) for r in inst[-61:-1] if r.get("foreign") is not None]
        last = dict(last, rank=round(sum(abs(last["foreign"]) > v for v in a) / len(a), 2) if len(a) >= 20 else None, days=len(a))
    return {"tdate": str(n), "m": m, "gap": x["gap"], "night": night, "inst": last, "expiring": [c for e, c in exps if e == str(n)],
            "next": next(({"date": e, "code": c} for e, c in exps if e > str(n)), None), "move": move, "asof": eod["asof"]}


def build_handoff():
    bars = cached("kline", 20, build_kline)["bars"]
    try:
        tick = cached("tick", 2, fetch_tick)
    except Exception:
        tick = None
    err = None
    try:
        inst = cached("night_inst", 600, night_inst)
    except Exception as e:                            # 法人資料拿不到時，其他項目照常顯示
        inst, err = [], str(e)
    move = cached(("terrain", "all"), 120, lambda: analytics.terrain("all"))["move"].get(1)
    return dict(handoff_calc(get_eod(), bars, tick, inst, move, now_tpe().replace(tzinfo=None)), inst_err=err, mkt=market_now())


# ---------- QFR 趨勢偵測（核心計算在 qfr.py，這裡只準備 K 線並輸出公開狀態） ----------
QFR_TFS = {"1": 20, "5": 45, "15": 100, "60": 400}  # 60 分的趨勢基準收斂慢，歷史太短會讓關鍵高低點因起算日而不同。各週期取用的日曆天數（超過 11 天的部分只讀已存檔的分 K）


def _kbar_cached(d):
    f = os.path.join(KBAR_DIR, f"{d}.json")
    if not os.path.exists(f):
        return []
    with open(f, encoding="utf-8") as fh:
        return json.load(fh)


def _agg(bars, tf):
    """與前端 aggregate() 相同的分 K 歸併規則（日盤從 08:45 起算）。"""
    out = []
    for b in bars:
        day = b[0] // 86400 * 86400
        hm = (b[0] - day) // 60
        if hm in (300, 825):      # 05:00、13:45 的收盤集合競價屬於前一根，不另成一根
            hm -= 1
        base = 525 if 525 <= hm < 825 else 0
        t = day + (base + (hm - base) // tf * tf) * 60
        if out and out[-1][0] == t:
            c = out[-1]
            c[2], c[3], c[4] = max(c[2], b[2]), min(c[3], b[3]), b[4]
        else:
            out.append([t, b[1], b[2], b[3], b[4]])
    return out


def _daily_history():
    """由已存檔的分 K 還原日盤日 K，補足盤後資料不夠長的暖機區間。"""
    out = []
    for name in sorted(os.listdir(KBAR_DIR)):
        try:
            d = dt.date.fromisoformat(name[:-5])
        except ValueError:
            continue
        day0 = calendar.timegm(d.timetuple())
        bars = [b for b in _kbar_cached(d) if 525 <= (b[0] - day0) // 60 < 825]
        if bars:
            out.append([day0, bars[0][1], max(b[2] for b in bars), min(b[3] for b in bars), bars[-1][4]])
    return out


def minute_bars(days):
    """最近 days 個日曆天的近月 1 分 K；超過 11 天的部分只讀已存檔的分 K。"""
    recent = cached("kline", 20, build_kline)["bars"]
    today, bars = now_tpe().date(), {}
    first = recent[0][0] if recent else wall_now()
    for i in range(11, days + 1):
        for b in _kbar_cached(today - dt.timedelta(days=i)):
            if b[0] < first:
                bars[b[0]] = b
    return [bars[k] for k in sorted(bars)] + recent


def build_qfr(tf):
    if tf == "D":
        days = {b[0]: b for b in cached("qfr_daily", 600, _daily_history)}
        for f in get_eod()["fut"]:
            t = calendar.timegm(dt.date.fromisoformat(f["date"]).timetuple())
            days[t] = [t, f["o"], f["h"], f["l"], f["c"]]
        candles = [days[k] for k in sorted(days)]
    else:
        n = int(tf)
        candles = _agg(minute_bars(QFR_TFS[tf]), n)
        while candles and candles[-1][0] + n * 60 > wall_now():  # 未收完的 K 不進引擎
            candles.pop()
    params = qfr.load_params(tf, symbol="TXF", market="TAIFEX")
    states, events = qfr.run(candles, params, "TXF", tf)
    return qfr.public(states, events, params, "TXF", tf)


def wall_now():
    return wall_ts(now_tpe().replace(tzinfo=None))


# ---------- HTTP ----------
class Handler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".webmanifest": "application/manifest+json"}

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
                return self.send_json(relabel(get_eod()))
            qs = urllib.parse.parse_qs(u.query)
            if u.path == "/api/kline":
                before = qs.get("before", [""])[0]
                if before.isdigit():
                    b = int(before)
                    return self.send_json(cached(("klb", b), 3600, lambda: build_kline_before(b)))
                return self.send_json(cached("kline", 20, build_kline))
            if u.path == "/api/qfr":
                tf = qs.get("tf", [""])[0]
                if tf != "D" and tf not in QFR_TFS:
                    return self.send_json({"error": "tf 參數錯誤"}, 400)
                return self.send_json(cached(("qfr", tf), 15, lambda: build_qfr(tf)))
            if u.path == "/api/space":
                return self.send_json(cached("space", 10, build_space))
            if u.path == "/api/history":
                return self.send_json(cached("history", 15, analytics.history))
            if u.path == "/api/handoff":
                return self.send_json(cached("handoff", 20, build_handoff))
            if u.path == "/api/terrain":
                code = qs.get("contract", ["all"])[0]
                if not code.isalnum():
                    return self.send_json({"error": "contract 參數錯誤"}, 400)
                return self.send_json(cached(("terrain", code), 120, lambda: analytics.terrain(code)))
            if u.path == "/api/insight":
                return self.send_json(cached("insight", 60, analytics.scorecard))
            if u.path == "/api/playbook":
                return self.send_json(tracker.status())
            if u.path == "/api/review":
                return self.send_json(cached("review", 20, tracker.report))
            if u.path == "/api/flow":
                code = qs.get("contract", [""])[0]
                if not code.isalnum():
                    return self.send_json({"error": "contract 參數錯誤"}, 400)
                return self.send_json(cached(("flow", code), 20, lambda: analytics.flow(code)))
            if u.path == "/api/tick":
                return self.send_json(dict(cached("tick", 2, fetch_tick), now=wall_now(), mkt=market_now()))
            if u.path == "/api/live":
                code = qs.get("contract", [""])[0]
                if code not in {c["code"] for c in get_eod()["contracts"]}:
                    return self.send_json({"error": "contract 參數錯誤"}, 400)
                return self.send_json(get_live(code))
            if u.path == "/api/strike":
                q = urllib.parse.parse_qs(u.query)
                code, ks = q.get("contract", [""])[0], q.get("k", [""])[0]
                c = next((c for c in get_eod()["contracts"] if c["code"] == code), None)
                if not c or not ks.isdigit() or int(ks) not in {int(s[0]) for s in c["strikes"]}:
                    return self.send_json({"error": "contract 或 k 參數錯誤"}, 400)
                key = ("strike", code, int(ks))
                if q.get("fill", [""])[0] == "1":
                    _live_cache[key] = (time.time(), build_strike(code, int(ks), True))
                return self.send_json(cached(key, 20, lambda: build_strike(code, int(ks))))
        except Exception as e:
            return self.send_json({"error": str(e)}, 502)
        return super().do_GET()

    def end_headers(self):
        if not self.path.startswith("/api/"):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()


load_calendar()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8765"))
    host = os.environ.get("HOST", "127.0.0.1")  # 上線時設 HOST=0.0.0.0
    analytics.start(sys.modules[__name__])
    tracker.start(sys.modules[__name__])
    threading.Thread(target=snap_loop, daemon=True).start()
    print(f"期權羅盤已啟動：http://{host}:{port}", flush=True)
    ThreadingHTTPServer((host, port), Handler).serve_forever()
