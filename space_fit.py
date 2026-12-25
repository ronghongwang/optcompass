#!/usr/bin/env python3
"""估計並驗證 space.py 的係數：python3 space_fit.py（需要 data/research.db，約一分鐘）。

前半期估計、後半期驗證，準度數字只取後半期；最後用全部資料重新估計，寫入 space_model.json。
"""
import bisect
import calendar
import datetime as dt
import json
import math
import os
import sqlite3
import sys

import space as Sp

POINTS = [0, 60, 120, 180, 300, 420, 540, 660, 780, 840, 1065, 1080, 1095, 1110, 1140, 1170, 1200, 1230, 1260, 1290, 1320, 1335, 1350]
GRID = [i / 20 for i in range(1, 41)]          # z：距離÷預估剩餘全距
WASH_Z = [.1, .2, .3, .45, .6, .8, 1, 1.3]     # 停損距離÷預估剩餘全距
WASH_M = [0, 300, 660, 1065, 1080, 1110, 1140, 1200, 1260, 1320]
DIST = [.1, .25, .5, .75, 1, 1.25, 1.5, 2]     # 驗證用的距離（以隱含日 1σ 為單位），兩側都算


def ols(X, y):
    n = len(X[0])
    A = [[sum(r[i] * r[j] for r in X) for j in range(n)] + [sum(r[i] * v for r, v in zip(X, y))] for i in range(n)]
    for i in range(n):
        p = max(range(i, n), key=lambda r: abs(A[r][i]))
        A[i], A[p] = A[p], A[i]
        for r in range(n):
            if r != i:
                f = A[r][i] / A[i][i]
                A[r] = [a - f * b for a, b in zip(A[r], A[i])]
    return [A[i][n] / A[i][i] for i in range(n)]


def load(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    fut = db.execute("select date,c from fut order by date").fetchall()
    bars = {}
    for ts, code, h, l, c, o in db.execute("select ts,code,h,l,c,o from bar order by ts"):
        bars.setdefault(code, []).append((ts, h, l, c, o))
    T = {c: [b[0] for b in v] for c, v in bars.items()}
    chain = {}
    for d, code, k, cp, vol, px in db.execute("select date,code,k,cp,vol,px from oi where vol>0"):
        chain.setdefault(d, {}).setdefault(code, []).append((k, cp == "C", px, vol))
    out = []
    for (d, F), (n, _) in zip(fut, fut[1:]):
        w = lambda x, h, m: calendar.timegm(dt.date.fromisoformat(x).timetuple()) + h * 3600 + m * 60
        t0, t8, t1 = w(d, 15, 0), w(n, 8, 45), w(n, 13, 46)
        for code in sorted(bars):              # 還有成交的最近月份
            i, j = bisect.bisect_left(T[code], t0), bisect.bisect_left(T[code], t1)
            if j - i > 300 and T[code][j - 1] >= t1 - 1800:
                break
        else:
            continue
        iv = Sp.atm_iv(F, dt.date.fromisoformat(d), chain.get(d, {}))
        if not iv:
            continue
        b, ts, rows = bars[code][i:j], T[code][i:j], {}
        gap = (dt.date.fromisoformat(n) - dt.date.fromisoformat(d)).days
        for m in POINTS:
            k = bisect.bisect_left(ts, t0 + m * 60 if m <= Sp.NIGHT_END else t8 + (m - Sp.OPEN) * 60)
            if k >= len(b):
                continue
            p, f = b[k - 1][3] if k else b[0][4], b[k:]
            hi, lo = (max(x[1] for x in b[:k]), min(x[2] for x in b[:k])) if k else (p, p)
            up, dn = max(max(x[1] for x in f) - p, 0) / p, max(p - min(x[2] for x in f), 0) / p
            rows[m] = dict(iv=iv, sofar=(hi - lo) / p, up=up, dn=dn, rem=up + dn, nh=(hi - p) / p, nl=(p - lo) / p, gap=gap, p=p, f=(b, k) if m in WASH_M else None)
        out.append((d, rows))
    return out


def quant(v, q):
    v = sorted(v)
    return v[min(int(len(v) * q), len(v) - 1)]


def fit(rows, m):
    L = lambda v: math.log(max(v, Sp.FLOOR))
    X = [Sp.features(m, r["iv"], r["sofar"], r["gap"]) for r in rows]
    c = {"m": m, "b": ols(X, [L(r["rem"]) for r in rows])}
    s = [Sp.scale(c, r["iv"], r["sofar"], r["gap"]) for r in rows]
    c["q"] = [quant([L(r["rem"]) - math.log(v) for r, v in zip(rows, s)], q) for q in (.1, .5, .9)]
    z = sorted([r[k] / v for r, v in zip(rows, s) for k in ("up", "dn")])
    pts = [(g, 1 - bisect.bisect_left(z, g) / len(z)) for g in GRID]
    best = None
    for top in [1 - i / 50 for i in range(16)]:      # 開盤跳空會直接越過近處價位，所以距離趨近 0 時機率不一定是 1
        p3 = [(math.log(g), math.log(-math.log(p / top)), math.sqrt(p * (1 - p)) * -math.log(p / top)) for g, p in pts if .02 < p < .98 * top]
        a, k = ols([[w, w * x] for x, _, w in p3], [w * y for _, y, w in p3])
        lam = math.exp(-a / k)
        err = sum((p - top * math.exp(-(g / lam) ** k)) ** 2 for g, p in pts)
        if best is None or err < best[0]:
            best = err, k, lam, top
    _, c["k"], c["lam"], c["top"] = best
    c["so"] = [quant([r["sofar"] / (r["iv"] / math.sqrt(252)) for r in rows], q / 10) for q in range(1, 10)] if m else [0] * 9
    return c


def prob(c, r, x):
    return c["top"] * math.exp(-(x / Sp.scale(c, r["iv"], r["sofar"], r["gap"]) / c["lam"]) ** c["k"])


def stops(rows, c):
    """每一筆、每個停損距離、多空各一次：[(z, 是否被掃到, 之後是否回到原價, 是否開盤就跳過停損價)]。"""
    out = []
    for r in rows:
        (b, k), p, s = r["f"], r["p"], Sp.scale(c, r["iv"], r["sofar"], r["gap"])
        for z in WASH_Z:
            for side in (1, -1):               # 1：多單，停損在下方；-1：空單，停損在上方
                st, hit = p * (1 - side * z * s), None
                for i in range(k, len(b)):
                    if (b[i][2] <= st) if side > 0 else (b[i][1] >= st):
                        hit = i
                        break
                if hit is None:
                    out.append((z, False, False, False))
                    continue
                back = any((x[1] >= p) if side > 0 else (x[2] <= p) for x in b[hit + 1:])
                out.append((z, True, back, (st - b[hit][4]) * side / p > .0005))
    return out


def by_z(recs, i):
    return [sum(r[i] for r in recs if r[0] == z and r[1]) / max(1, sum(r[1] for r in recs if r[0] == z)) for z in WASH_Z]


def main(path):
    data = load(path)
    half = len(data) // 2
    tr, te = data[:half], data[half:]
    print(f"{len(data)} 個交易日；估計 {tr[0][0]}～{tr[-1][0]}，驗證 {te[0][0]}～{te[-1][0]}")
    allp, valid = [], []
    print("時刻   剩餘全距R2  觸及Brier技巧(對歷史平均) 八成區間涵蓋  再創新高:預測/實際  再創新低")
    for m in POINTS:
        a, b = [r[m] for _, r in tr if m in r], [r[m] for _, r in te if m in r]
        c = fit(a, m)
        L = lambda v: math.log(max(v, Sp.FLOOR))
        res = [L(r["rem"]) - math.log(Sp.scale(c, r["iv"], r["sofar"], r["gap"])) for r in b]
        y = [L(r["rem"]) for r in b]
        mu = sum(y) / len(y)
        r2 = 1 - sum(e * e for e in res) / sum((v - mu) ** 2 for v in y)
        cover = sum(c["q"][0] <= e <= c["q"][2] for e in res) / len(res)
        n0 = n1 = n2 = 0
        for g in DIST:
            base = sum(r[s] >= g * r["iv"] / 252 ** .5 for r in a for s in ("up", "dn")) / len(a) / 2
            for r in b:
                x = g * r["iv"] / 252 ** .5
                p = prob(c, r, x)
                for s in ("up", "dn"):
                    hit = r[s] >= x
                    n0, n1, n2 = n0 + (hit - base) ** 2, n1 + (hit - p) ** 2, n2 + 1
                    allp.append((p, hit, m, s, r["gap"]))
        nh = (sum(prob(c, r, r["nh"]) for r in b) / len(b), sum(r["up"] > r["nh"] for r in b) / len(b)) if m else (0, 0)
        nl = (sum(prob(c, r, r["nl"]) for r in b) / len(b), sum(r["dn"] > r["nl"] for r in b) / len(b)) if m else (0, 0)
        valid.append(cover)
        print(f"{m:5} {r2:8.3f} {1 - n1 / n0:12.3f} {cover:14.3f}      {nh[0]:.2f}/{nh[1]:.2f}   {nl[0]:.2f}/{nl[1]:.2f}   k={c['k']:.2f} lam={c['lam']:.3f} top={c['top']:.2f}")

    def table(rows, name):
        out = []
        for i in range(10):
            s = [r for r in rows if i / 10 <= r[0] < (i + 1) / 10 or i == 9 and r[0] >= 1]
            if s:
                out.append([round(sum(r[0] for r in s) / len(s), 3), round(sum(r[1] for r in s) / len(s), 3), len(s)])
        print(name, " ".join(f"{p:.0%}→{h:.0%}" for p, h, _ in out))
        return out
    cal = table(allp, "校準 全部")
    for name, f in (("夜盤", lambda r: r[2] < 840), ("開盤前", lambda r: r[2] in (840, 1065)), ("日盤", lambda r: r[2] > 1065),
                    ("上方", lambda r: r[3] == "up"), ("下方", lambda r: r[3] == "dn"), ("跨假日", lambda r: r[4] > 1 and r[2] <= 1065), ("平日", lambda r: r[4] == 1)):
        table([r for r in allp if f(r)], name)
    # 停損被掃到之後又回到原價的比例：只跟「距離÷預估剩餘全距」有關，各時段與前後半期都接近
    A, B, G = [], [], []
    for m in WASH_M:
        a, b = [r[m] for _, r in tr if m in r], [r[m] for _, r in te if m in r]
        c = fit(a, m)
        x, y = stops(a, c), stops(b, c)
        A, B = A + x, B + y
        G += x + y if m == 1065 else []
    pred, real, hits = by_z(A, 2), by_z(B, 2), sum(r[1] for r in B)
    for z, p, h in zip(WASH_Z, pred, real):
        print(f"  停損距離 {z:.2f}：估計期回到原價 {p:.0%}，驗證期 {h:.0%}")
    allw, gapw = by_z(A + B, 2), by_z(G, 3)
    wash = {"z": WASH_Z, "back": [round(v, 3) for v in allw], "gap": [round(v, 3) for v in gapw], "test": [[round(p, 3), round(h, 3)] for p, h in zip(pred, real)],
            "error": round(sum(abs(p - h) for p, h in zip(pred, real)) / len(pred), 4), "hits": hits}
    print("回到原價平均誤差", wash["error"], "跳空", wash["gap"])
    rnd = lambda o: {k: [round(x, 5) for x in v] if isinstance(v, list) else round(v, 5) for k, v in o.items()}
    pts = [rnd(fit([r[m] for _, r in data if m in r], m)) for m in POINTS]
    out = {"from": data[0][0], "to": data[-1][0], "days": len(data), "test_from": te[0][0], "test_days": len(te), "calibration": cal, "cover": round(sum(valid) / len(valid), 3),
           "error": round(sum(abs(p - h) * n for p, h, n in cal) / sum(n for *_, n in cal), 4), "wash": wash, "points": pts}
    with open(Sp.MODEL, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print("平均校準誤差", out["error"], "→", Sp.MODEL)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "research.db"))
