"""期權羅盤 — 歷史庫、部位集中區驗證、莊家行為事件、盤中籌碼採集

全部存在 data/hist.db（SQLite，標準函式庫）。由 server.py 啟動時呼叫 start(server 模組)。
時間戳一律是「台北牆上時間當成 UTC」的秒數，與 K 線一致。
"""
import calendar
import collections
import concurrent.futures
import datetime as dt
import os
import sqlite3
import threading
import time

import market

HIST_DAYS = int(os.environ.get("HIST_DAYS", "180"))   # 盤後歷史回補天數
TICK_DAYS = int(os.environ.get("TICK_DAYS", "12"))    # 逐筆成交回補天數（盤中籌碼）
NEAR = 0.08          # 部位集中區搜尋範圍：現價 ±8%（與前端一致）
# 觸及／穿越的容許距離隨波動調整：取「現價比例」與「近 10 日平均振幅比例」較大者
TOL_TOUCH, ATR_TOUCH = 0.001, 0.05   # 觸及：進到集中區 0.1% 或 5% 日振幅內
TOL_BREAK, ATR_BREAK = 0.002, 0.15   # 穿越：超過集中區 0.2% 或 15% 日振幅才算突破
DAY = dt.timedelta(days=1)

srv = None
_db = None
_lock = threading.RLock()
state = {"phase": "尚未啟動", "done": 0, "total": 0, "err": None, "ready": False, "ts": 0}

SCHEMA = """
create table if not exists oi(date text, code text, k real, cp text, oi int, vol int, px real,
  primary key(date, code, k, cp)) without rowid;
create table if not exists fut(date text primary key, o real, h real, l real, c real, v int);
create table if not exists inst(date text primary key, ffut int);
create table if not exists settle(code text primary key, date text, price real);
create table if not exists levels(date text, code text, expiry text, front int, month int, F real,
  cw real, cw_oi int, cw_doi int, pw real, pw_oi int, pw_doi int, pain real, sd real,
  sum_c int, sum_p int, primary key(date, code));
create table if not exists verdict(date text, code text, kind text, level real, result text, final int,
  ndate text, touch_ts int, max_pen real, bounce real, close real, dist0 real, dte int, doi int, conc real,
  tt real, tb real, primary key(date, code, kind));
create table if not exists event(id integer primary key, ts int, date text, code text, type text, k real,
  slot int, src text, bias int, title text, detail text, unique(date, code, type, k, slot));
create table if not exists flow(ts int, code text, cvol int, pvol int, cprem real, pprem real,
  cnet int, pnet int, src text, primary key(ts, code)) without rowid;
create table if not exists flowk(tdate text, cday text, code text, k real, cp text, vol int, prem real, net int,
  primary key(tdate, cday, code, k, cp)) without rowid;
create table if not exists meta(k text primary key, v text);
create index if not exists event_ts on event(ts);
"""


def q(sql, args=()):
    with _lock:
        return _db.execute(sql, args).fetchall()


def x(sql, args=()):
    with _lock:
        _db.execute(sql, args)
        _db.commit()


def xm(sql, rows):
    with _lock:
        _db.executemany(sql, rows)
        _db.commit()


def wall(d, hh=0, mm=0):
    return calendar.timegm((d.year, d.month, d.day, hh, mm, 0))


def from_wall(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).replace(tzinfo=None)


def tdate_of(ts):
    """牆上時間 → 所屬交易日（夜盤與休市日算下一個交易日）。"""
    return str(market.trade_date(from_wall(ts)))


def D(s):
    return dt.date.fromisoformat(s)


def fnum(n):
    return f"{n:,.0f}"


def sg(n):
    return ("+" if n > 0 else "") + fnum(n)


# ---------- 盤後歷史回補 ----------
def sync_eod():
    today = srv.now_tpe().date()
    last = q("select max(date) from oi")[0][0]
    first = today - dt.timedelta(days=HIST_DAYS)
    d = max(D(last), first) if last else first
    start = str(d)
    while d <= today:
        e = min(d + dt.timedelta(days=29), today)
        state["phase"] = f"回補盤後未平倉 {d} ～ {e}"
        rows = srv.finmind_get(srv.FINMIND, {"dataset": "TaiwanOptionDaily", "data_id": "TXO",
                                             "start_date": str(d), "end_date": str(e)}, timeout=240)
        xm("insert or replace into oi values (?,?,?,?,?,?,?)",
           [(r["date"], r["contract_date"], r["strike_price"], "C" if r["call_put"] == "call" else "P",
             r["open_interest"], r["volume"], r["settlement_price"] or r["close"])
            for r in rows if r["trading_session"] == "position" and (r["open_interest"] or r["volume"])])
        d = e + DAY
    best = {}
    for r in srv.finmind("TaiwanFuturesDaily", "TX", start):
        if r["trading_session"] != "position" or "/" in r["contract_date"]:
            continue
        b = best.get(r["date"])
        if b is None or r["volume"] > b[5]:
            best[r["date"]] = (r["date"], r["open"], r["max"], r["min"], r["close"], r["volume"])
    xm("insert or replace into fut values (?,?,?,?,?,?)", list(best.values()))
    xm("insert or replace into inst values (?,?)",
       [(r["date"], r["long_open_interest_balance_volume"] - r["short_open_interest_balance_volume"])
        for r in srv.finmind("TaiwanFuturesInstitutionalInvestors", "TX", start)
        if r["institutional_investors"].startswith("外資")])
    try:  # 最後結算價需要 FinMind Backer 等級；沒有就略過結算事件
        xm("insert or replace into settle values (?,?,?)",
           [(r["contract_month"], r["date"], r["settlement_price"])
            for r in srv.finmind("TaiwanOptionFinalSettlementPrice", "TXO", start)])
    except Exception:
        pass


def calc_levels(date, F, rows, prev):
    """單日所有合約的籌碼價位。rows/prev：(code,k,cp,oi,vol,px)。"""
    by = {}
    for code, k, cp, oi, vol, px in rows:
        s = by.setdefault(code, {}).setdefault(k, [0, 0, 0, 0])  # coi, cpx, poi, ppx
        if cp == "C":
            s[0], s[1] = oi, px
        else:
            s[2], s[3] = oi, px
    pv = {(code, k, cp): oi for code, k, cp, oi, _, _ in prev}
    out = []
    for code, st in by.items():
        try:
            exp = srv.expiry_of(code)
        except Exception:
            continue
        if str(exp) <= date:
            continue
        ks = sorted(k for k, v in st.items() if v[0] or v[2])
        sum_c, sum_p = sum(st[k][0] for k in ks), sum(st[k][2] for k in ks)
        if len(ks) < 3 or sum_c + sum_p < 500:
            continue
        pool = [k for k in ks if abs(k - F) <= F * NEAR] or ks
        # 只看價外側：Call 取收盤價以上、Put 取收盤價以下，部位集中區才不會落在價格的另一側
        cw = max([k for k in pool if k >= F] or [ks[-1]], key=lambda k: st[k][0])
        pw = max([k for k in pool if k <= F] or [ks[0]], key=lambda k: st[k][2])
        # 最大痛點：前綴和，O(n)
        n = len(ks)
        c_cnt = c_sum = 0
        callpay = []
        for k in ks:
            callpay.append(k * c_cnt - c_sum)
            c_cnt += st[k][0]
            c_sum += st[k][0] * k
        p_cnt = p_sum = 0
        putpay = [0] * n
        for i in range(n - 1, -1, -1):
            k = ks[i]
            putpay[i] = p_sum - k * p_cnt
            p_cnt += st[k][2]
            p_sum += st[k][2] * k
        pain = ks[min(range(n), key=lambda i: callpay[i] + putpay[i])]
        priced = [k for k, v in st.items() if v[1] > 0 and v[3] > 0]
        sd = 0
        if priced:
            atm = min(sorted(priced), key=lambda k: abs(k - F))
            sd = (st[atm][1] + st[atm][3]) / 0.8
        out.append([date, code, str(exp), 0, 0, F, cw, st[cw][0], st[cw][0] - pv.get((code, cw, "C"), 0),
                    pw, st[pw][2], st[pw][2] - pv.get((code, pw, "P"), 0), pain, sd, sum_c, sum_p])
    if out:
        min(out, key=lambda r: (r[2], r[1]))[3] = 1
        months = [r for r in out if len(r[1]) == 6]
        if months:
            min(months, key=lambda r: r[2])[4] = 1
    return out


LEVEL_ALGO = "otm1"   # 價位算法版本：改定義時換名稱，歷史價位、驗證與盤後事件會自動重算


def levels_current():
    return q("select v from meta where k='level_algo'") == [(LEVEL_ALGO,)]


def build_levels():
    dates = [r[0] for r in q("select distinct date from oi order by date")]
    fut = dict(q("select date, c from fut"))
    fresh = not levels_current()
    have = set() if fresh else {r[0] for r in q("select distinct date from levels")}
    todo = [d for i, d in enumerate(dates) if d in fut and (d not in have or i >= len(dates) - 2)]
    done = []
    for d in todo:
        i = dates.index(d)
        rows = q("select code,k,cp,oi,vol,px from oi where date=?", (d,))
        prev = q("select code,k,cp,oi,vol,px from oi where date=?", (dates[i - 1],)) if i else []
        done.append((d, calc_levels(d, fut[d], rows, prev)))
    with _lock:                 # 全部算完才一次換掉，查詢端不會看到算到一半的結果
        if fresh:
            _db.execute("delete from levels")
            _db.execute("delete from verdict")
            _db.execute("insert or replace into meta values ('level_algo', ?)", (LEVEL_ALGO,))
        for d, out in done:
            _db.execute("delete from levels where date=?", (d,))
            _db.executemany("insert into levels values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", out)
        _db.commit()


# ---------- 部位集中區驗證 ----------
def next_tday(d, tdays):
    """d 之後的下一個交易日：優先用已知的期貨交易日，否則查休市日曆。"""
    i = tdays.get(d)
    if i is not None and i + 1 < len(tdays["_"]):
        return D(tdays["_"][i + 1])
    return market.next_open(D(d))


_bar_cache = {}


def day_bars(d):
    b = _bar_cache.get(d)
    if b is None:
        try:
            b = srv.kbar_day(d)
        except Exception:
            b = []
        if d in srv._kbar_ok:  # 已定案（不會再回補）的日子才留在記憶體
            if len(_bar_cache) > 400:
                _bar_cache.clear()
            _bar_cache[d] = b
    return b


def window_bars(d0, d1, t0, t1):
    bars = {}
    d = d0
    while d <= d1:
        for b in day_bars(d):
            bars[b[0]] = b
        d += DAY
    if (srv.now_tpe().date() - d1).days <= 1:  # 最近的夜盤、日盤可能還沒進 FinMind：補上期交所當盤資料
        try:
            for b in srv.cached("kline", 20, srv.build_kline)["bars"]:
                bars.setdefault(b[0], b)
        except Exception:
            pass
    return [bars[t] for t in sorted(bars) if t0 <= t < t1]


def tolerances(F, atr):
    return max(F * TOL_TOUCH, atr * ATR_TOUCH), max(F * TOL_BREAK, atr * ATR_BREAK)


def atr_map():
    rows = q("select date, h - l from fut order by date")
    out = {}
    for i, (d, _) in enumerate(rows):
        w = [r[1] for r in rows[max(0, i - 9):i + 1]]
        out[d] = sum(w) / len(w)
    return out


def judge(sign, L, F0, bars, tt, tb):
    """sign=+1 上方（Call 集中區）、-1 下方（Put 集中區）。"""
    if sign * (F0 - L) > 0:
        return {"result": "na"}
    touch, pen, bounce = None, -1e18, 0.0
    for b in bars:
        p = sign * ((b[2] if sign > 0 else b[3]) - L)
        pen = max(pen, p)
        if touch is None and p >= -tt:
            touch = b[0]
        if touch is not None:
            bounce = max(bounce, -sign * ((b[3] if sign > 0 else b[2]) - L))
    close = bars[-1][4]
    if touch is None:
        res = "untested"
    elif sign * (close - L) > 0:
        res = "broken"
    elif pen > tb:
        res = "fake"
    else:
        res = "held"
    return {"result": res, "touch": touch, "pen": pen, "bounce": bounce, "close": close}


def verify_all():
    if not os.environ.get("FINMIND_TOKEN"):
        return
    tl = [r[0] for r in q("select date from fut order by date")]
    tdays = {d: i for i, d in enumerate(tl)}
    tdays["_"] = tl
    now = srv.wall_now()
    atr = atr_map()
    final = {(r[0], r[1]) for r in q("select date, code from verdict where kind='cw' and final=1")}
    targets = [r for r in q("select date,code,expiry,F,cw,cw_oi,cw_doi,pw,pw_oi,pw_doi,pain,sum_c,sum_p "
                            "from levels where front=1 or month=1 order by date") if (r[0], r[1]) not in final]
    need = set()
    for r in targets:
        d = D(r[0])
        while d <= next_tday(r[0], tdays):
            need.add(d)
            d += DAY
    need = sorted(d for d in need if d not in _bar_cache)
    state.update(phase="下載分 K 以驗證部位集中區", done=0, total=len(need))
    with concurrent.futures.ThreadPoolExecutor(6) as ex:
        for _ in ex.map(day_bars, need):
            state["done"] += 1
    out = []
    for date, code, expiry, F, cw, cw_oi, cw_doi, pw, pw_oi, pw_doi, pain, sum_c, sum_p in targets:
        d0, n = D(date), next_tday(date, tdays)
        t0 = wall(d0, 15, 0)
        t1 = wall(n, 13, 30) if expiry == str(n) else wall(n, 13, 45)
        bars = window_bars(d0, n, t0, t1)
        if len(bars) < 60:
            continue
        fin = 1 if now >= t1 and bars[-1][0] >= t1 - 900 else 0
        dte = (D(expiry) - d0).days
        tt, tb = tolerances(F, atr.get(date, 0))
        for kind, sign, L, doi, conc in (("cw", 1, cw, cw_doi, cw_oi / sum_c if sum_c else 0),
                                         ("pw", -1, pw, pw_doi, pw_oi / sum_p if sum_p else 0)):
            j = judge(sign, L, F, bars, tt, tb)
            out.append((date, code, kind, L, j["result"], fin, str(n), j.get("touch"), j.get("pen"),
                        j.get("bounce"), j.get("close"), abs(L - F), dte, doi, conc, tt, tb))
        close, d0p = bars[-1][4], abs(F - pain)
        if d0p <= tt:
            res = "pinned" if abs(close - pain) <= tb else "away"
        else:
            res = "toward" if abs(close - pain) < d0p else "away"
        out.append((date, code, "pain", pain, res, fin, str(n), None, None, None, close, d0p, dte, 0, 0, tt, tb))
    xm("insert or replace into verdict values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", out)


# ---------- 莊家行為事件（盤後） ----------
def gen_events():
    ev = []

    def add(ts, date, code, typ, k, bias, title, detail):
        ev.append((ts, date, code, typ, k, 0, "eod", bias, title, detail))

    lv = q("select date,code,expiry,front,month,F,cw,cw_oi,cw_doi,pw,pw_oi,pw_doi,pain,sd from levels "
           "where front=1 or month=1 order by date")
    last = {}
    for date, code, expiry, front, month, F, cw, cw_oi, cw_doi, pw, pw_oi, pw_doi, pain, sd in lv:
        ts = wall(D(date), 13, 45)
        name = srv.contract_label(code).split(" ")[0]
        p = last.get(code)
        if p:
            for side, typ, new, old, noi, ndoi in (("Call 集中區", "shift_cw", cw, p["cw"], cw_oi, cw_doi),
                                                   ("Put 集中區", "shift_pw", pw, p["pw"], pw_oi, pw_doi)):
                if new != old:
                    up = new > old
                    add(ts, date, code, typ, new, 0,
                        f"{name} {side}{'上移' if up else '下移'} {fnum(old)}→{fnum(new)}",
                        f"新位置未平倉 {fnum(noi)} 口（當日 {sg(ndoi)}）。")
                else:
                    old_oi = p["cw_oi"] if typ == "shift_cw" else p["pw_oi"]
                    if old_oi and (noi - old_oi) / old_oi <= -0.2 and old_oi - noi >= 500:
                        add(ts, date, code, "unwind_" + typ[-2:], new, 0,
                            f"{name} {side} {fnum(new)} 減倉 {(noi - old_oi) / old_oi:.0%}",
                            f"未平倉由 {fnum(old_oi)} 降到 {fnum(noi)} 口。")
        last[code] = {"cw": cw, "pw": pw, "cw_oi": cw_oi, "pw_oi": pw_oi}

    # 單日最大增倉履約價：建倉位置與成交換手比
    dates = [r[0] for r in q("select distinct date from levels order by date")]
    for i, date in enumerate(dates[1:], 1):
        cur = {(r[0], r[1], r[2]): r for r in q("select code,k,cp,oi,vol from oi where date=?", (date,))}
        prv = {(r[0], r[1], r[2]): r[3] for r in q("select code,k,cp,oi from oi where date=?", (dates[i - 1],))}
        for code, F, cw_oi, pw_oi in q("select code,F,cw_oi,pw_oi from levels where date=? and (front=1 or month=1)", (date,)):
            name = srv.contract_label(code).split(" ")[0]
            for cp, wall_oi, word in (("C", cw_oi, "Call"), ("P", pw_oi, "Put")):
                best = None
                for (c, k, s), r in cur.items():
                    if c == code and s == cp and abs(k - F) <= F * NEAR:
                        doi = r[3] - prv.get((c, k, s), 0)
                        if best is None or doi > best[1]:
                            best = (k, doi, r[4], r[3])
                if not best or best[1] < max(500, wall_oi * 0.15):
                    continue
                k, doi, vol, oi = best
                otm = k >= F if cp == "C" else k <= F
                mean = f"{'價外' if otm else '價內'} {word} 新增部位"
                add(wall(D(date), 13, 45), date, code, "build_" + cp.lower(), k, 0,
                    f"{name} {word} {fnum(k)} 大增 {sg(doi)} 口",
                    f"{mean}。當日成交 {fnum(vol)} 口，新倉佔成交 {min(doi / vol, 1) if vol else 0:.0%}，累計 {fnum(oi)} 口。")

    # 集中區被越過後隔日的部位反應
    for date, code, kind, level, ndate in q("select date,code,kind,level,ndate from verdict "
                                            "where result='broken' and final=1 and kind in ('cw','pw')"):
        cp = "C" if kind == "cw" else "P"
        a = q("select oi from oi where date=? and code=? and k=? and cp=?", (date, code, level, cp))
        b = q("select oi from oi where date=? and code=? and k=? and cp=?", (ndate, code, level, cp))
        if not a or not b or not a[0][0]:
            continue
        ch = (b[0][0] - a[0][0]) / a[0][0]
        side = "Call 集中區" if kind == "cw" else "Put 集中區"
        if ch <= -0.15:
            word, mean = "部位減少", "原有部位出場"
        elif ch >= 0.1:
            word, mean = "部位增加", "該價位又有新部位"
        else:
            word, mean = "部位未動", "變化不大"
        add(wall(D(ndate), 13, 45), ndate, code, "react_" + kind, level, 0,
            f"{srv.contract_label(code).split(' ')[0]} {side} {fnum(level)} 被越過後{word}",
            f"未平倉 {fnum(a[0][0])} → {fnum(b[0][0])} 口（{ch:+.0%}）：{mean}。")

    # 結算位置
    for code, sdate, price in q("select code, date, price from settle"):
        r = q("select date,cw,pw,pain from levels where code=? and date<? order by date desc limit 1", (code, sdate))
        if not r:
            continue
        _, cw, pw, pain = r[0]
        where = "高於 Call 集中區" if price > cw else "低於 Put 集中區" if price < pw else "落在兩個集中區之間"
        add(wall(D(sdate), 13, 30), sdate, code, "settle", price, 0,
            f"{srv.contract_label(code).split(' ')[0]} {code} 結算 {fnum(price)}",
            f"{where}（Put 集中區 {fnum(pw)}／Call 集中區 {fnum(cw)}），距最大痛點 {fnum(pain)} {sg(price - pain)} 點。")

    # 外資期貨淨部位大幅調整
    series = q("select date, ffut from inst order by date")
    for i in range(21, len(series)):
        dlt = series[i][1] - series[i - 1][1]
        base = sum(abs(series[j][1] - series[j - 1][1]) for j in range(i - 20, i)) / 20
        if abs(dlt) >= max(3000, 2 * base):
            add(wall(D(series[i][0]), 13, 45), series[i][0], "TX", "inst", 0, 1 if dlt > 0 else -1,
                f"外資台指期單日{'偏多' if dlt > 0 else '偏空'}調整 {sg(dlt)} 口",
                f"淨部位 {sg(series[i][1])} 口，調整幅度為近 20 日平均的 {abs(dlt) / base if base else 0:.1f} 倍。")

    with _lock:
        _db.execute("delete from event where src='eod'")
        _db.executemany("insert or ignore into event(ts,date,code,type,k,slot,src,bias,title,detail) "
                        "values (?,?,?,?,?,?,?,?,?,?)", ev)
        _db.commit()


# ---------- 盤中籌碼：主動方向推估（即時快照與逐筆回補共用） ----------
FLOW_ALGO = "tick2"   # 算法版本：改算法時換名稱，近 TICK_DAYS 天會自動重新回補


def session_key(ts):
    """同一盤（夜盤或日盤）的識別；換盤時價格基準重來。"""
    hm = ts % 86400 // 60
    return tdate_of(ts), 525 <= hm < 870


def minute_sign(st, key, px):
    """該分鐘最後成交價相對前一個有成交的分鐘：漲＝主動買 +1、跌＝主動賣 -1、平盤沿用、首筆 0。

    即時快照一分鐘只看得到一次最後成交價，逐筆回補也用同樣的資訊計算，事後數字才能和盤中看到的相比。"""
    last = st.get(key)
    sdir = 0 if last is None else (last[1] if px == last[0] else (1 if px > last[0] else -1))
    st[key] = (px, sdir)
    return sdir


def flow_minutes(rows):
    """逐筆成交（ts 分鐘, code, k, cp, 價, 雙邊量；依時間排序）→ [ts, code, k, cp, 口數, 權利金, 主動方向]。"""
    out, cur, st = [], {}, {}

    def flush(key):
        a = cur[key]
        a[6] = minute_sign(st, (session_key(a[0]),) + key, a[7])
        out.append(a[:7])

    for ts, code, k, cp, px, v in rows:
        key = (code, k, cp)
        a = cur.get(key)
        if a and a[0] != ts:
            flush(key)
            a = None
        if a is None:
            a = cur[key] = [ts, code, k, cp, 0, 0.0, 0, px]
        a[4] += v / 2                # 逐筆檔的量是買＋賣雙邊合計
        a[5] += px * v / 2
        a[7] = px
    for key in cur:
        flush(key)
    return out


# ---------- 盤中籌碼：逐筆成交回補 ----------
def sync_ticks():
    if not os.environ.get("FINMIND_TOKEN"):
        return
    today = srv.now_tpe().date()
    days = [today - dt.timedelta(days=i) for i in range(TICK_DAYS, -1, -1)]  # 含今天：先補已收盤的夜盤時段
    done = {r[0] for r in q("select k from meta where k like ?", (FLOW_ALGO + ":%",))}
    days = [d for d in days if d.weekday() != 6 and f"{FLOW_ALGO}:{d}" not in done]
    for n, d in enumerate(days):
        state.update(phase=f"回補盤中逐筆成交 {d}", done=n, total=len(days))
        try:
            rows = srv.finmind_get(srv.FINMIND, {"dataset": "TaiwanOptionTick", "data_id": "TXO",
                                                 "start_date": str(d)}, timeout=300)
        except Exception:
            return  # 等級不足或暫時失敗：改由即時快照累積
        base = wall(d)
        mins, ks = {}, {}
        rows.sort(key=lambda r: r["date"])
        for ts, code, k, cp, v, prem, sdir in flow_minutes(
                (base + int(r["date"][11:13]) * 3600 + int(r["date"][14:16]) * 60, r["contract_date"],
                 r["ExercisePrice"], r["PutCall"], r["price"], r["volume"]) for r in rows):
            m = mins.setdefault((ts, code), [0, 0, 0.0, 0.0, 0, 0])
            o = 0 if cp == "C" else 1
            m[o] += v
            m[2 + o] += prem
            m[4 + o] += sdir * v
            a = ks.setdefault((tdate_of(ts), code, k, cp), [0, 0.0, 0])
            a[0] += v
            a[1] += prem
            a[2] += sdir * v
        if not rows:
            continue
        last = max(ts for ts, _ in mins)
        with _lock:
            # 逐筆涵蓋到的時段取代即時快照（快照的履約價累計另存在 cday 加 s 的列）
            _db.execute("delete from flow where ts>=? and ts<=?", (base, last))
            _db.execute("delete from flowk where cday=?", (str(d),))
            if d < today:
                _db.execute("delete from flowk where cday=?", (f"{d}s",))
            elif last >= base + 13 * 3600 + 1800:
                _db.execute("delete from flowk where cday=? and tdate=?", (f"{d}s", str(d)))
            _db.executemany("insert or replace into flow values (?,?,?,?,?,?,?,?,'tick')",
                            [(ts, code, *m) for (ts, code), m in mins.items()])
            _db.executemany("insert or replace into flowk values (?,?,?,?,?,?,?,?)",
                            [(td, str(d), code, k, cp, *a) for (td, code, k, cp), a in ks.items()])
            if d < today:
                _db.execute("insert or replace into meta values (?, '1')", (f"{FLOW_ALGO}:{d}",))
            _db.commit()


# ---------- 盤中籌碼：即時快照採集 ----------
_prev = {}     # (code, mt) → {"td": 交易日, "vol": {(k,cp): 累計量}, "t0": 起始分鐘}
_recent = collections.defaultdict(collections.deque)  # (code,k,cp) → [(分鐘, 增量)]
_total = collections.defaultdict(int)                 # (code,k,cp) → 本盤累計增量


def watch_codes():
    today = str(srv.now_tpe().date())
    cs = sorted((c for c in srv.get_eod()["contracts"] if c["expiry"] >= today), key=lambda c: (c["expiry"], c["code"]))
    codes = [c["code"] for c in cs[:2]]
    m = next((c["code"] for c in cs if len(c["code"]) == 6), None)
    if m and m not in codes:
        codes.append(m)
    return codes


def in_session():
    return market.session(srv.now_tpe().replace(tzinfo=None)) is not None


def live_event(ts, td, code, typ, k, bias, title, detail, slot=0):
    x("insert or ignore into event(ts,date,code,type,k,slot,src,bias,title,detail) values (?,?,?,?,?,?,'live',?,?,?)",
      (ts, td, code, typ, k, slot, bias, title, detail))


def collect_once():
    if not in_session():
        return
    mt, _ = srv.session_now()
    now = srv.wall_now()
    minute = now // 60 * 60
    td = tdate_of(now)
    cday = f"{from_wall(now).date()}s"
    for code in watch_codes():
        data = srv.fetch_live(code, mt)
        fut = data.get("fut")
        F = fut["last"] if fut else 0
        cur = {(qt[0], qt[1]): qt for qt in data["quotes"]}
        p = _prev.get((code, mt))
        if not p or p["td"] != td:
            _prev[(code, mt)] = {"td": td, "vol": {key: v[5] for key, v in cur.items()}, "t0": minute,
                                 "px": {key: (v[2], 0) for key, v in cur.items() if v[2]}}
            for key in [k for k in _recent if k[0] == code]:
                del _recent[key]
                _total.pop(key, None)
            continue
        agg, rows = [0, 0, 0.0, 0.0, 0, 0], []
        for (k, cp), v in cur.items():
            dv = v[5] - p["vol"].get((k, cp), 0)
            if dv <= 0:      # 換資料來源時累計量可能略少，保留較大值才不會重複計量
                continue
            p["vol"][(k, cp)] = v[5]
            last = v[2]
            sdir = minute_sign(p["px"], (k, cp), last) if last else 0
            o = 0 if cp == "C" else 1
            agg[o] += dv
            agg[2 + o] += last * dv
            agg[4 + o] += sdir * dv
            rows.append((td, cday, code, k, cp, dv, last * dv, sdir * dv))
            dq = _recent[(code, k, cp)]
            dq.append((minute, dv, sdir * dv))
            while dq and dq[0][0] <= minute - 300:
                dq.popleft()
            _total[(code, k, cp)] += dv
        if rows:
            with _lock:
                _db.execute("insert into flow values (?,?,?,?,?,?,?,?,'snap') on conflict(ts,code) do update set "
                            "cvol=cvol+excluded.cvol, pvol=pvol+excluded.pvol, cprem=cprem+excluded.cprem, "
                            "pprem=pprem+excluded.pprem, cnet=cnet+excluded.cnet, pnet=pnet+excluded.pnet",
                            (minute, code, *agg))
                _db.executemany("insert into flowk values (?,?,?,?,?,?,?,?) on conflict(tdate,cday,code,k,cp) do update set "
                                "vol=vol+excluded.vol, prem=prem+excluded.prem, net=net+excluded.net", rows)
                _db.commit()
        if F:
            live_signals(code, F, now, minute, td, max(1, (minute - p["t0"]) / 300))


def live_signals(code, F, now, minute, td, spans):
    """盤中事件：觸及／越過集中區、集中區附近放量、單一履約價爆量。這些就是日後盤中提醒的觸發點。"""
    lv = q("select cw,cw_oi,pw,pw_oi,F from levels where code=? order by date desc limit 1", (code,))
    name = srv.contract_label(code).split(" ")[0]
    tt, tb = tolerances(F, (q("select avg(x) from (select h - l as x from fut order by date desc limit 10)")[0][0] or 0))

    def burst(k, cp):
        dq = _recent.get((code, k, cp)) or ()
        s5 = sum(v for t, v, _ in dq if t > minute - 300)
        n5 = sum(n for t, _, n in dq if t > minute - 300)
        return s5, n5, _total.get((code, k, cp), 0) / spans

    if lv:
        cw, cw_oi, pw, pw_oi, F0 = lv[0]
        for kind, sign, L, oi, word, cp in (("cw", 1, cw, cw_oi, "Call 集中區", "C"), ("pw", -1, pw, pw_oi, "Put 集中區", "P")):
            if sign * (F0 - L) > 0:
                continue  # 盤後收盤時就已越過的不再追蹤
            pen = sign * (F - L)
            if pen > tb:
                live_event(now, td, code, "break_" + kind, L, 0,
                           f"{name} {'突破' if sign > 0 else '跌破'} {word} {fnum(L)}",
                           f"台指期 {fnum(F)}，已越過集中區 {fnum(pen)} 點（集中區 {fnum(oi)} 口）。")
            elif pen >= -tt:
                live_event(now, td, code, "touch_" + kind, L, 0, f"{name} 觸及 {word} {fnum(L)}",
                           f"台指期 {fnum(F)}，距集中區 {fnum(abs(pen))} 點（集中區 {fnum(oi)} 口）。")
                s5, n5, avg = burst(L, cp)
                if s5 >= max(200, 3 * avg) and spans >= 3:
                    live_event(now, td, code, "defense_" + kind, L, 0,
                               f"{name} {word} {fnum(L)} 附近放量 {fnum(s5)} 口",
                               f"價格貼近集中區時 5 分鐘成交 {fnum(s5)} 口（平常約 {fnum(avg)} 口），"
                               f"推估{'賣方' if n5 < 0 else '買方'}主動。", slot=minute // 1800)
    if spans >= 3:
        for (c, k, cp), dq in list(_recent.items()):
            if c != code:
                continue
            s5, n5, avg = burst(k, cp)
            if s5 >= max(400, 4 * avg):
                buy = n5 > 0
                bias = (1 if buy else -1) * (1 if cp == "C" else -1)
                live_event(now, td, code, "flow_" + cp.lower(), k, bias,
                           f"{name} {'Call' if cp == 'C' else 'Put'} {fnum(k)} 5 分鐘爆量 {fnum(s5)} 口",
                           f"為本盤平均的 {s5 / avg if avg else 0:.1f} 倍，推估{'買方' if buy else '賣方'}主動"
                           f"（淨 {sg(n5)} 口），台指期 {fnum(F)}。", slot=minute // 1800)


# ---------- 對外查詢 ----------
RES = ("held", "fake", "broken")


def build_stats(rows):
    """rows：已定案的集中區驗證結果。回傳各分組的守住率。"""
    def stat(label, sub):
        n = len(sub)
        cnt = {r: sum(1 for v in sub if v["result"] == r) for r in RES}
        tested = sum(cnt.values())
        b = [v["bounce"] for v in sub if v["result"] in RES and v["bounce"] is not None]
        return {"label": label, "n": n, "tested": tested, **cnt,
                "rate": round(cnt["held"] / tested, 4) if tested else None,
                "bounce": round(sum(b) / len(b), 1) if b else None}

    rows = [r for r in rows if r["result"] != "na"]
    fam = lambda r: "月選" if len(r["code"]) == 6 else "週選"
    groups = []

    def group(name, keyfn, order):
        groups.append({"name": name, "rows": [stat(lbl, [r for r in rows if keyfn(r) == lbl]) for lbl in order]})

    groups.append({"name": "整體", "rows": [stat("全部集中區", rows)]})
    group("集中區類型", lambda r: "Call 集中區" if r["kind"] == "cw" else "Put 集中區", ["Call 集中區", "Put 集中區"])
    group("類型 × 合約", lambda r: ("Call 集中區・" if r["kind"] == "cw" else "Put 集中區・") + fam(r),
          ["Call 集中區・週選", "Call 集中區・月選", "Put 集中區・週選", "Put 集中區・月選"])
    group("距結算天數", lambda r: "1 天內" if r["dte"] <= 1 else "2–3 天" if r["dte"] <= 3 else "4–7 天" if r["dte"] <= 7 else "8 天以上",
          ["1 天內", "2–3 天", "4–7 天", "8 天以上"])
    group("集中區當日增減倉", lambda r: "增倉" if r["doi"] > 0 else "減倉或持平", ["增倉", "減倉或持平"])
    group("籌碼集中度（集中區佔同側未平倉）", lambda r: "15% 以上" if r["conc"] >= .15 else "8–15%" if r["conc"] >= .08 else "8% 以下",
          ["15% 以上", "8–15%", "8% 以下"])
    key = {}
    for r in rows:
        key.setdefault(r["kind"] + ("M" if len(r["code"]) == 6 else "W"), []).append(r)
    return {"groups": groups, "by": {k: stat(k, v) for k, v in key.items()}}


def history():
    lv = [dict(zip(("date", "code", "expiry", "front", "month", "F", "cw", "cw_oi", "cw_doi", "pw", "pw_oi",
                    "pw_doi", "pain", "sd"), r))
          for r in q("select date,code,expiry,front,month,F,cw,cw_oi,cw_doi,pw,pw_oi,pw_doi,pain,sd from levels "
                     "where front=1 or month=1 order by date")]
    vd = [dict(zip(("date", "code", "kind", "level", "result", "final", "ndate", "touch", "pen", "bounce", "close",
                    "dist0", "dte", "doi", "conc", "tt", "tb"), r)) for r in q("select * from verdict order by date")]
    pains = [v for v in vd if v["kind"] == "pain" and v["final"]]
    conv = [v for v in pains if v["result"] != "away"]
    ev = [dict(zip(("id", "ts", "date", "code", "type", "k", "src", "bias", "title", "detail"), r))
          for r in q("select id,ts,date,code,type,k,src,bias,title,detail from event "
                   "where title not like '%牆%' order by ts")]   # 改名前的盤中事件用的是舊價位定義，保留在庫裡但不顯示
    return {"state": dict(state), "params": {"touch": TOL_TOUCH, "brk": TOL_BREAK, "atr_touch": ATR_TOUCH, "atr_brk": ATR_BREAK, "days": HIST_DAYS},
            "levels": lv, "verdicts": vd, "events": ev,
            "stats": build_stats([v for v in vd if v["kind"] in ("cw", "pw") and v["final"]]),
            "pain": {"n": len(pains), "toward": len(conv), "rate": round(len(conv) / len(pains), 4) if pains else None}}


# ---------- 預測力成績單：選擇權籌碼對行情到底準不準 ----------
def _sign(v):
    return (v > 0) - (v < 0)


def grade(rate, base, n, calib=False):
    """把命中率翻成白話評語。calib=True 表示「越接近理論值越好」（例如預期波動的涵蓋率）。"""
    if rate is None or n < 20:
        return "few"
    if calib:
        return "good" if abs(rate - base) <= 0.10 else "off"
    edge = rate - base
    return "good" if edge >= 0.07 else "bad" if edge <= -0.07 else "coin"


def _metric(key, hits, base, calib=False, **extra):
    n, h = len(hits), sum(1 for v in hits if v)
    rate = round(h / n, 4) if n else None
    base = round(base, 4) if base is not None else None
    return {"key": key, "n": n, "hit": h, "rate": rate, "base": base,
            "grade": grade(rate, base, n, calib) if base is not None else "info", **extra}


def _dir_metric(key, pairs, **extra):
    """pairs：(預測方向, 實際漲跌)。對照組是「永遠猜同一邊」能拿到的命中率。"""
    pairs = [(a, b) for a, b in pairs if a and b]
    up = sum(1 for _, b in pairs if b > 0)
    base = max(up, len(pairs) - up) / len(pairs) if pairs else None
    return _metric(key, [_sign(a) == _sign(b) for a, b in pairs], base, **extra)


def scorecard_calc(fut, lv, settle, ff, verdicts):
    """純計算。fut：{date:(o,h,l,c)}；lv：levels 列（dict）；settle：{code:price}；ff：{date:外資期貨淨口數}；
    verdicts：已定案的集中區驗證（dict，含 kind/result）。"""
    tl = sorted(fut)
    nxt = {d: tl[i + 1] for i, d in enumerate(tl[:-1])}
    prv = {d: tl[i - 1] for i, d in enumerate(tl) if i}
    close = lambda d: fut[d][3]
    ret = lambda d: close(nxt[d]) - close(d) if d in nxt else 0
    front = {r["date"]: r for r in lv if r["front"]}
    month = {r["date"]: r for r in lv if r["month"]}
    inside = lambda r: r["pw"] < r["cw"] and r["pw"] <= r["F"] <= r["cw"]

    rng, rng_c, days = [], [], []
    for d in tl:
        r = front.get(d)
        row = {"date": d, "c": close(d), "h": fut[d][1], "l": fut[d][2]}
        if r:
            row.update(pw=r["pw"], cw=r["cw"], pain=r["pain"])
            if d in nxt and inside(r):
                c1 = close(nxt[d])
                ok = r["pw"] <= c1 <= r["cw"]
                rng.append(ok)
                rng_c.append(abs(c1 - r["F"]) <= (r["cw"] - r["pw"]) / 2)
                row["hit"] = ok
        if d in ff:
            row["ff"] = ff[d]
            if d in prv and prv[d] in ff:
                row["dff"] = ff[d] - ff[prv[d]]
                if d in nxt and row["dff"] and ret(d):
                    row["ffhit"] = _sign(row["dff"]) == _sign(ret(d))
        days.append(row)

    st, st_c, sdc, pn, pn_err, f_err = [], [], [], [], [], []
    for r in lv:
        sp = settle.get(r["code"])
        if sp is None:
            continue
        if inside(r):
            st.append(r["pw"] <= sp <= r["cw"])
            st_c.append(abs(sp - r["F"]) <= (r["cw"] - r["pw"]) / 2)
        if r["sd"] and r["sd"] > 0:
            sdc.append(abs(sp - r["F"]) <= r["sd"])
        if r["pain"] != r["F"]:
            pn.append(abs(sp - r["pain"]) < abs(sp - r["F"]))
            pn_err.append(abs(sp - r["pain"]))
            f_err.append(abs(sp - r["F"]))

    vs = [v for v in verdicts if v["kind"] in ("cw", "pw") and v["result"] != "na"]
    tested = [v for v in vs if v["result"] in RES]
    avg = lambda a: round(sum(a) / len(a), 1) if a else None
    share = lambda a: sum(1 for v in a if v) / len(a) if a else None

    dff = [(row["dff"], ret(row["date"])) for row in days if "dff" in row and row["date"] in nxt]
    mags = sorted(abs(a) for a, _ in dff if a)
    cut = mags[int(len(mags) * 2 / 3)] if mags else 0
    shift, pcr = [], []
    for d in tl:
        r, p = month.get(d), month.get(prv.get(d))
        if not r or d not in nxt:
            continue
        if p and p["code"] == r["code"]:
            shift.append(((r["cw"] + r["pw"]) - (p["cw"] + p["pw"]), ret(d)))
        if r["sum_c"]:
            pcr.append((1 if r["sum_p"] >= r["sum_c"] else -1, ret(d)))

    metrics = [
        _metric("range_next", rng, share(rng_c)),
        _metric("range_settle", st, share(st_c)),
        _metric("sd_cover", sdc, 0.683, calib=True),
        _metric("pain_settle", pn, 0.5, err=avg(pn_err), err_base=avg(f_err)),
        _metric("wall_far", [v["result"] == "untested" for v in vs], None),
        _metric("wall_hold", [v["result"] == "held" for v in tested], 0.5,
                fake=sum(1 for v in tested if v["result"] == "fake"),
                broken=sum(1 for v in tested if v["result"] == "broken")),
        _dir_metric("foreign", dff),
        _dir_metric("foreign_big", [(a, b) for a, b in dff if abs(a) >= cut and cut]),
        _dir_metric("shift", shift),
        _dir_metric("pcr", pcr),
    ]
    return {"metrics": metrics, "days": days}


def scorecard():
    fut = {r[0]: r[1:] for r in q("select date,o,h,l,c from fut order by date")}
    keys = ("date", "code", "expiry", "front", "month", "F", "cw", "pw", "pain", "sd", "sum_c", "sum_p")
    lv = [dict(zip(keys, r)) for r in q("select " + ",".join(keys) + " from levels where front=1 or month=1 order by date")]
    settle = dict(q("select code, price from settle"))
    ff = dict(q("select date, ffut from inst where ffut is not null"))
    vd = [{"kind": r[0], "result": r[1]} for r in q("select kind, result from verdict where final=1")]
    out = scorecard_calc(fut, lv, settle, ff, vd)
    last = q("select max(date) from event where src='eod'")[0][0]
    ev = [dict(zip(("date", "code", "type", "k", "bias", "title", "detail"), r)) for r in
          q("select date,code,type,k,bias,title,detail from event where src='eod' and date=? order by id", (last,))] if last else []
    out.update(ready=state["ready"], span=[out["days"][0]["date"], out["days"][-1]["date"]] if out["days"] else None,
               events=ev, events_date=last)
    return out


def flow(code):
    since = srv.wall_now() - (TICK_DAYS + 3) * 86400
    rows = q("select ts,cvol,pvol,cprem,pprem,cnet,pnet from flow where code=? and ts>=? order by ts", (code, since))
    td = tdate_of(srv.wall_now())
    have = q("select max(tdate) from flowk where code=? and tdate<=?", (code, td))[0][0]
    ks = q("select k,cp,sum(vol),sum(prem),sum(net) from flowk where code=? and tdate=? group by k,cp order by k",
           (code, have)) if have else []
    src = q("select src from flow where code=? order by ts desc limit 1", (code,))
    return {"code": code, "rows": rows, "tdate": have, "strikes": ks, "src": src[0][0] if src else None}


# ---------- 背景工作 ----------
def cycle():
    sync_eod()
    state["phase"] = "計算歷史籌碼價位"
    build_levels()
    verify_all()
    state["phase"] = "偵測莊家行為事件"
    gen_events()
    state.update(ready=True, ts=time.time())
    sync_ticks()
    state.update(phase="完成", done=0, total=0, err=None, ts=time.time())


def worker():
    while True:
        try:
            cycle()
            wait = 300 if in_session() else 1800
        except Exception as e:
            state.update(err=f"{type(e).__name__}: {e}", phase="發生錯誤，稍後重試")
            wait = 120
        time.sleep(wait)


def collector():
    rec = 0
    while True:
        t = time.time()
        if t - rec >= 300:  # 每 5 分鐘把期交所當盤分 K 落地，沒人開網頁也不會漏掉換盤前的資料
            rec = t
            try:
                srv.record_live()
            except Exception as e:
                state["record_err"] = f"{type(e).__name__}: {e}"
        try:
            if state["ready"]:
                collect_once()
        except Exception as e:
            state["collect_err"] = f"{type(e).__name__}: {e}"
        time.sleep(max(5, 60 - (time.time() - t)))


# ---------- 籌碼地形圖：各履約價未平倉隨時間的變化 ----------
TERRAIN_DAYS, TERRAIN_NEAR = 90, 0.12


def terrain_calc(oi, fut, code="all"):
    """oi：{日期: {合約: {(履約價, C/P): 口數}}}；fut：{日期: 收盤}。

    每天只算盤後仍未結算的合約，今昔都用同一批合約相減；到期歸零的部位不會被當成減倉。
    回傳逐日 [履約價, Call 未平倉, Call 增減, Put 未平倉, Put 增減]，以及近 1、5 日的淨增減。"""
    dates = [d for d in sorted(oi) if d in fut]

    def diff(d, p):
        live = [c for c in oi[d] if (code == "all" or c == code) and srv.expiry_of(c) > D(d)]
        out = {}
        for i, day in ((0, d), (2, p)):
            for c in live if day else ():
                for (k, cp), n in oi[day].get(c, {}).items():
                    if abs(k - fut[d]) <= fut[d] * TERRAIN_NEAR:
                        out.setdefault(k, [0, 0, 0, 0])[i + (cp == "P")] += n
        return [[int(k), a, a - c if p else 0, b, b - e if p else 0] for k, (a, b, c, e) in sorted(out.items())]

    days = [{"date": d, "F": fut[d], "k": diff(d, dates[i - 1] if i else None)} for i, d in enumerate(dates)]
    if code != "all":                      # 合約掛牌第一天沒有前一日可比，之前的日子沒有資料
        days = [x for x in days if x["k"]]
    move = {}
    for n in (1, 5):
        if len(dates) > n:
            r = [(k, a, b) for k, _, a, _, b in diff(dates[-1], dates[-1 - n])]
            pick = lambda i, up: [[x[0], x[i]] for x in sorted(r, key=lambda x: -x[i] if up else x[i])[:3] if (x[i] if up else -x[i]) >= 50]
            move[n] = {"from": dates[-1 - n], "c_up": pick(1, True), "c_dn": pick(1, False), "p_up": pick(2, True), "p_dn": pick(2, False)}
    return {"code": code, "asof": dates[-1] if dates else None, "days": days, "move": move}


def terrain(code="all"):
    ds = [r[0] for r in q("select distinct date from oi order by date desc limit ?", (TERRAIN_DAYS,))]
    if not ds:
        return {"code": code, "asof": None, "days": [], "move": {}}
    oi = {}
    for d, c, k, cp, n in q("select date,code,k,cp,oi from oi where date>=?", (ds[-1],)):
        oi.setdefault(d, {}).setdefault(c, {})[(k, cp)] = n
    return terrain_calc(oi, dict(q("select date,c from fut where date>=?", (ds[-1],))), code)


def attach(server_module):
    """開啟歷史庫，不啟動背景執行緒。"""
    global srv, _db
    srv = server_module
    _db = sqlite3.connect(os.path.join(srv.DATA, "hist.db"), check_same_thread=False)
    _db.execute("pragma journal_mode=wal")
    _db.executescript(SCHEMA)
    state["ready"] = bool(q("select 1 from verdict limit 1")) and levels_current()   # 舊算法的價位不拿出來顯示


def start(server_module):
    attach(server_module)
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=collector, daemon=True).start()
