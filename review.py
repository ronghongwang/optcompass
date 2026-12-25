"""前向紀錄稽核與檢討：每個交易日收盤後，檢查紀錄完不完整、和定案資料合不合，再與回測並列。

完整的定義：該交易日有成交的每一根 5 分 K 都在收完後 10 分鐘內判斷過，而且缺少的 K 不超過 GAP_MAX 根。
只有觸發當下就判斷到的劇本算前向成績；事後補算的另外標示，不列入統計。
"""
import bisect
import json
import os
import random

import analytics as A
import notify
import playbook as P

NIGHT, DAY_BARS, SETTLE_BARS = 156, 60, 57      # 16:00 起的夜盤、日盤、結算日日盤各有幾根 5 分 K
GAP_MAX = 6                                     # 容許缺幾根（暫停交易、來源漏資料）；漲跌停鎖死的日子會超過，要人工看
TARGET = 20                                     # 第四階段完成標準：連續完整的交易日數
WINDOW, MIN_N, BOOT = 30, 30, 2000
SCHEMA = """
create table if not exists playbook_bar(date text, ts int, seen int, primary key(date, ts));
create table if not exists playbook_day(date text primary key, ndate text, code text, expect int, bars int, ontime int,
  diff text, trades text, rules text, checked int);
"""


def expected(settle):
    return NIGHT + (SETTLE_BARS if settle else DAY_BARS)


def complete(r):
    return r["ontime"] == r["bars"] and r["expect"] - r["bars"] <= GAP_MAX


def label(kind, side):
    return P.NAMES[kind] + ("做多" if side > 0 else "做空")


def compare(log, alerts, day):
    """盤中存下的紀錄，和用收盤後資料重算的結果差在哪裡。log、alerts 是資料庫的列，day 是重算完的 Day。"""
    stage = {"near": "接近", "trigger": "觸發", "exit": "出場"}
    old = {(k, s, g): (o, t, round(p, 2)) for k, s, g, o, t, p in log}
    new = {(e["kind"], e["side"], e["stage"]): (e["outcome"], e["ts"], round(e["price"], 2)) for e in day.log}
    name = lambda k: label(k[0], k[1]) + stage[k[2]]
    out = [name(k) + "：盤中有、重算沒有" for k in old if k not in new] + \
          [name(k) + "：重算有、盤中沒有" for k in new if k not in old] + \
          [name(k) + "：時間或價格不同" for k in old if k in new and old[k] != new[k]]
    a, b = {(k, round(p, 2), t) for k, p, t in alerts}, {(x["kind"], round(x["price"], 2), x["ts"]) for x in day.alerts}
    if a != b:
        out.append(f"價位提醒：盤中多 {len(a - b)} 則、少 {len(b - a)} 則")
    return out


def control(t, sessions):
    """前向對照組：同方向、同一時刻，在前 WINDOW 個交易日進場，停損與目標的距離比例相同。"""
    e, side, v = t["entry"], t["side"], []
    sd = side * (e - t["level"]) / e
    td = None if t["target"] is None else side * (t["target"] - e) / e
    for b5 in sessions:
        i = next((i for i, b in enumerate(b5) if b[0] % 86400 == t["entry_ts"] % 86400), None)
        if i is not None:
            v.append(P.exit_path(b5, i, side, sd, td))
    return sum(v) / len(v) if v else None


def mean(v):
    v = [x for x in v if x is not None]
    return round(sum(v) / len(v), 4) if v else None


_bt = (None, None)


def backtest(path):
    global _bt
    try:
        m = os.path.getmtime(path)
        if _bt[0] != m:
            with open(path, encoding="utf-8") as fh:
                _bt = (m, json.load(fh))
        return _bt[1]
    except (OSError, ValueError):
        return None


def spread(pcts, n):
    """回測裡隨機抽 n 筆的平均淨報酬，95% 落在哪個範圍。前向結果落在裡面，就看不出和回測有差別。"""
    if not n or not pcts:
        return None
    rnd = random.Random(1)
    v = sorted(sum(rnd.choices(pcts, k=n)) / n for _ in range(BOOT))
    return [round(v[int(BOOT * .025)], 4), round(v[int(BOOT * .975)], 4)]


def side_by_side(trades, bt):
    """trades：前向成績（只含即時判斷到的）。每組劇本一列，最後一列是合計。"""
    bt = bt if bt and bt.get("rules") == P.RULES_VERSION else None
    back, rows = (bt or {}).get("trades", []), []
    groups = [(k, s) for k in P.NAMES for s in (1, -1)] + [None]
    for g in groups:
        pick = lambda ts: [t for t in ts if g is None or (t["kind"], t["side"]) == g]
        f, b = pick(trades), pick(back)
        r = {"name": label(*g) if g else "合計", "n": len(f), "win": mean([t["points"] > 0 for t in f]),
             "pct": mean([t["pct"] for t in f]), "points": mean([t["points"] for t in f]), "ctl": mean([t["ctl"] for t in f]),
             "bt_n": len(b), "bt_win": mean([t["points"] > 0 for t in b]), "bt_pct": mean([t["pct"] for t in b]),
             "bt_ctl": mean([t["ctl"] for t in b]), "range": spread([t["pct"] for t in b], len(f))}
        r["verdict"] = ("none" if not f else "few" if len(f) < MIN_N else "nobt" if not r["range"] else
                        "below" if r["pct"] < r["range"][0] else "above" if r["pct"] > r["range"][1] else "same")
        rows.append(r)
    return rows


def streak(days):
    """days 依日期排序、都已收盤。回傳 (目前連續完整天數, 最長連續天數)。"""
    cur = best = 0
    for d in days:
        cur = cur + 1 if d["complete"] else 0
        best = max(best, cur)
    return cur, best


def build(q, info, bt):
    """info：目前追蹤狀態（Tracker.info）；尚未收盤的交易日列在最後，open=True，不列入連續天數。"""
    cols = ("date", "ndate", "code", "expect", "bars", "ontime", "diff", "trades", "rules")
    days = [dict(zip(cols, r)) for r in q(f"select {','.join(cols)} from playbook_day order by date")]
    for d in days:
        d["diff"], d["trades"], d["open"] = json.loads(d["diff"]), json.loads(d["trades"]), False
        d["complete"] = complete(d)
    if info and info.get("date") and info["date"] not in {d["date"] for d in days}:
        n, ok = q("select count(*),coalesce(sum(seen-ts<=?),0) from playbook_bar where date=?", (notify.LATE, info["date"]))[0]
        days.append({"date": info["date"], "ndate": info["ndate"], "code": info["code"], "open": True, "complete": False,
                     "expect": expected(info["expiry"] == info["ndate"]), "bars": n, "ontime": ok, "diff": [], "trades": [],
                     "rules": P.RULES_VERSION})
    al = {}
    for d, ts, seen, tg in q("select date,ts,seen,tg from notify_log"):
        al.setdefault(d, []).append((seen - ts, tg))
    for d in days:
        v = al.get(d["date"], [])
        lag = sorted(x for x, _ in v if x <= notify.LATE)
        d["alerts"] = {"n": len(v), "ontime": len(lag), "lag": lag[len(lag) // 2] if lag else None,
                       "sent": sum(s == "sent" for _, s in v), "failed": sum(s in ("failed", "unknown") for _, s in v)}
    closed = [d for d in days if not d["open"]]
    cur, best = streak(closed)
    fwd = [t for d in closed if d["rules"] == P.RULES_VERSION for t in d["trades"] if t["live"]]
    return {"days": days, "streak": cur, "best": best, "target": TARGET, "rows": side_by_side(fwd, bt), "min_n": MIN_N,
            "backtest": bt and {"from": bt["from"], "to": bt["to"], "same_rules": bt.get("rules") == P.RULES_VERSION}}
