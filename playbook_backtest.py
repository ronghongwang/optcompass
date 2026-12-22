"""劇本回測：python3 research.py backtest。規則全部來自 playbook.py，這裡只負責餵資料、對照組與統計。

對照組：同方向、同一時刻，在前後 30 個交易日（不含當日）進場，套用同樣的停損與目標距離與出場規則。
通過標準（事先訂定）：樣本 ≥ 30、平均淨報酬 > 0、相對對照組超額報酬的 95% 信賴區間下緣 > 0、前後兩半期間超額皆為正。
"""
import bisect
import concurrent.futures as cf
import datetime as dt
import json
import multiprocessing as mp
import os
import random

import analytics as A
import playbook as P
import qfr
import research
import server as srv

A.srv = srv      # analytics 平常由 server 啟動時接上
OUT = os.path.join(srv.DATA, "playbook_backtest.json")
MIN_N, WINDOW, BOOT = 30, 30, 2000
S = []          # 每個交易日：date、bars5、lv、qs（每根 5 分 K 收完時的 60 分 QFR 狀態）
CLOCK = []      # 每個交易日：{時刻: 5 分 K 索引}


def load():
    db = research.connect()
    fut = db.execute("select date,h,l,c from fut order by date").fetchall()
    dates = [r[0] for r in fut]
    sessions, all1 = [], []
    for i in range(len(dates) - 1):
        d0, n = A.D(dates[i]), A.D(dates[i + 1])
        t0, t1 = A.wall(d0, 15, 0), A.wall(n, 13, 45)
        by, vol = {}, {}
        for ts, code, o, h, l, c, v in db.execute("select * from bar where ts>=? and ts<? order by ts", (t0, t1)):
            by.setdefault(code, []).append([ts, o, h, l, c])
            vol[code] = vol.get(code, 0) + v
        if vol:
            sessions.append((i, n, t1, by[max(vol, key=vol.get)]))
            all1 += sessions[-1][3]
    states, _ = qfr.run(srv._agg(all1, 60), qfr.load_params("60", symbol="TXF", market="TAIFEX"), "TXF", "60")
    ends = [s["timestamp"] + 3600 for s in states]

    def q_at(t):
        k = bisect.bisect_right(ends, t) - 1
        return states[k] if k >= qfr.warmup_bars(qfr.load_params("60")) and qfr.ready(states[k]) else None

    prev, out = [], []
    for i, n, t1, b1 in sessions:
        d, F = dates[i], fut[i][3]
        rows = db.execute("select code,k,cp,oi,vol,px from oi where date=?", (d,)).fetchall()
        lv = next((r for r in A.calc_levels(d, F, rows, prev) if r[3]), None)
        prev = rows
        if not lv or i < 10:
            continue
        code, expiry = lv[1], lv[2]
        w = fut[i - 9:i + 1]
        tt, tb = A.tolerances(F, sum(r[1] - r[2] for r in w) / len(w))
        oi = {cp: {r[1]: r[3] for r in rows if r[0] == code and r[2] == cp} for cp in "CP"}
        end = A.wall(n, 13, 30) if expiry == str(n) else t1
        b5 = srv._agg([b for b in b1 if A.wall(A.D(d), 16, 0) <= b[0] < end], 5)
        if len(b5) < 50 or lv[6] <= lv[9]:      # 資料不足，或 Call 牆不高於 Put 牆（沒有區間可言）
            continue
        out.append({"date": d, "code": code, "bars": b5, "qs": [q_at(b[0] + P.BAR) for b in b5],
                    "lv": {"F": F, "cw": lv[6], "pw": lv[9], "sd": lv[13], "tt": tt, "tb": tb,
                           "cw2": P.next_wall(oi["C"], lv[6], F, 1), "pw2": P.next_wall(oi["P"], lv[9], F, -1)}})
    return out, states, all1


def run_session(j, use_qfr=True, flow=None):
    s, trades = S[j], []
    ps = P.setups(s["lv"], use_qfr)
    for b, q in zip(s["bars"], s["qs"]):
        f = flow(b[0] + P.BAR) if flow else None
        for p in ps:
            p.on_bar(b, q, f)
    for p in ps:
        p.finish(s["bars"][-1][0] + P.BAR, s["bars"][-1][4])
        r = p.result()
        if r:
            r.update(date=s["date"], code=s["code"], j=j)
            trades.append(r)
    return trades


def control(t):
    e, side = t["entry"], t["side"]
    sd = side * (e - t["level"]) / e
    td = None if t["target"] is None else side * (t["target"] - e) / e
    clk, v = t["entry_ts"] % 86400, []
    for j in range(max(0, t["j"] - WINDOW), min(len(S), t["j"] + WINDOW + 1)):
        i = CLOCK[j].get(clk)
        if j != t["j"] and i is not None:
            v.append(P.exit_path(S[j]["bars"], i, side, sd, td))
    return (sum(v) / len(v), sum(x > 0 for x in v) / len(v)) if v else None


def work(arg):
    j, use = arg
    out = []
    for t in run_session(j, use):
        c = control(t)
        if c:
            t["ctl"], t["ctl_win"] = c
            out.append(t)
    return out


def summarize(ts):
    """ts：同一劇本的交易。信賴區間以交易日為單位重抽，避免同日多空兩筆被當成獨立樣本。"""
    n = len(ts)
    if not n:
        return {"n": 0, "pass": False}
    mean = lambda v: sum(v) / len(v)
    ex = {}
    for t in ts:
        ex.setdefault(t["date"], []).append(t["pct"] - t["ctl"])
    days, rnd = [(sum(v), len(v)) for v in ex.values()], random.Random(1)
    boots = []
    for _ in range(BOOT):
        smp = rnd.choices(days, k=len(days))
        boots.append(sum(a for a, _ in smp) / sum(b for _, b in smp))
    boots.sort()
    o = sorted(ts, key=lambda t: t["entry_ts"])
    half = [mean([t["pct"] - t["ctl"] for t in h]) if h else 0 for h in (o[:n // 2], o[n // 2:])]
    r = {"n": n, "win": mean([t["points"] > 0 for t in ts]), "ctl_win": mean([t["ctl_win"] for t in ts]),
         "pct": mean([t["pct"] for t in ts]), "points": mean([t["points"] for t in ts]),
         "ctl_pct": mean([t["ctl"] for t in ts]), "excess": mean([t["pct"] - t["ctl"] for t in ts]),
         "ci": [boots[int(BOOT * .025)], boots[int(BOOT * .975)]], "halves": half,
         "outcomes": {k: sum(t["outcome"] == k for t in ts) for k in ("TARGET", "STOPPED", "TIMEOUT")}}
    r["pass"] = n >= MIN_N and r["pct"] > 0 and r["ci"][0] > 0 and min(half) > 0
    return {k: round(v, 4) if isinstance(v, float) else v for k, v in r.items()}


def direction_test(states, bars):
    """60 分 QFR 突破本身有沒有方向性：突破後 h 小時同向比例，對照同期所有 60 分 K。"""
    T, out = [b[0] for b in bars], []

    def px(t):
        i = bisect.bisect_left(T, t)
        return bars[i][4] if i < len(T) else None

    for h in (4, 24, 72):
        base = {}
        for s in states:
            a, z = px(s["timestamp"] + 3600), px(s["timestamp"] + 3600 + h * 3600)
            if a and z:
                base[s["timestamp"]] = (z - a) / a * 100
        for ev, sg in (("UP", 1), ("DOWN", -1)):
            r = [sg * base[s["timestamp"]] for s in states if s["breakoutEvent"] == ev and s["timestamp"] in base]
            allr = [sg * v for v in base.values()]
            if r:
                out.append({"event": ev, "hours": h, "n": len(r), "hit": round(sum(v > 0 for v in r) / len(r), 4),
                            "base": round(sum(v > 0 for v in allr) / len(allr), 4),
                            "pct": round(sum(r) / len(r), 4), "base_pct": round(sum(allr) / len(allr), 4)})
    return out


def main():
    global S, CLOCK
    S, states, bars = load()
    CLOCK = [{b[0] % 86400: i for i, b in enumerate(s["bars"])} for s in S]
    res = {"rules": P.RULES_VERSION, "from": S[0]["date"], "to": S[-1]["date"], "sessions": len(S),
           "direction": direction_test(states, bars), "setups": {}}
    trades = {}
    with cf.ProcessPoolExecutor(6, mp_context=mp.get_context("fork")) as ex:
        for use in (True, False):
            trades[use] = [t for r in ex.map(work, [(j, use) for j in range(len(S))], chunksize=20) for t in r]
    for use, name in ((True, "qfr"), (False, "no_qfr")):
        for k in P.NAMES:
            for sd in (1, -1):
                res["setups"][f"{k}:{'long' if sd > 0 else 'short'}:{name}"] = summarize(
                    [t for t in trades[use] if t["kind"] == k and t["side"] == sd])
    res["trades"] = trades[True]
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False)
    print(res["rules"], res["from"], "～", res["to"], res["sessions"], "個交易日")
    for r in res["direction"]:
        print("60分突破", r)
    print(f"{'劇本':24}{'n':>5}{'勝率':>7}{'對照':>7}{'淨%':>8}{'對照%':>8}{'超額%':>8}  95%CI              前半/後半          達標/失效/逾時 通過")
    for k, r in res["setups"].items():
        if r["n"]:
            print(f"{k:26}{r['n']:5}{r['win']:7.1%}{r['ctl_win']:7.1%}{r['pct']:8.3f}{r['ctl_pct']:8.3f}{r['excess']:8.3f}"
                  f"  [{r['ci'][0]:+.3f},{r['ci'][1]:+.3f}]  {r['halves'][0]:+.3f}/{r['halves'][1]:+.3f}  "
                  f"{'/'.join(str(v) for v in r['outcomes'].values()):>12}  {'是' if r['pass'] else '否'}")
    return 0
