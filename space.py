"""今日空間：從現在到本交易日收盤，價格還可能走多遠、碰到某個價位的機率。純計算，不碰網路與資料庫。

做法：用近月選擇權隱含波動率與本交易日已走幅度，估計「剩餘全距」；價位離現價的距離除以剩餘全距得到 z，
觸及機率＝top × exp(−(z/λ)^k)。各時刻的係數由 space_fit.py 用 2022 年起的 1 分 K 估出，存在 space_model.json。
交易日從前一個交易日 15:00 夜盤算到當日 13:45。機率只描述幅度，不含漲跌方向。
"""
import datetime as dt
import json
import math
import os

import market

END, OPEN, NIGHT_END = 1365, 1065, 840      # 從 15:00 起算的分鐘數：日盤收盤、日盤開盤、夜盤收盤
FLOOR = 0.0002                              # 幅度取對數前的下限（2 bp）
MODEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "space_model.json")
_model = None


def model():
    global _model
    if _model is None:
        with open(MODEL, encoding="utf-8") as f:
            _model = json.load(f)
    return _model


def _cdf(x):
    return .5 * math.erfc(-x / math.sqrt(2))


def implied_vol(F, k, call, px, days):
    """Black-76、利率 0，二分法。算不出合理值時回傳 None。"""
    t, lo, hi = max(days, .5) / 365, .02, 3.0
    if px <= 1 or F <= 0:
        return None
    for _ in range(32):
        s = (lo + hi) / 2
        v = s * math.sqrt(t)
        d1 = math.log(F / k) / v + v / 2
        p = F * _cdf(d1) - k * _cdf(d1 - v) if call else k * _cdf(v - d1) - F * _cdf(-d1)
        lo, hi = (s, hi) if p < px else (lo, s)
    return lo if .03 < lo < 2.5 else None


def atm_iv(F, date, chain):
    """chain：{合約代號: [(履約價, 是否 Call, 價格, 成交量)]}。取 5 天以上最近到期的合約，價平附近 4 檔價外選擇權的平均。"""
    exps = {}
    for code in chain:
        try:
            n = (market.expiry(code) - date).days
        except (ValueError, IndexError):
            continue
        if n >= 5:
            exps[code] = n
    for code in sorted(exps, key=lambda c: (exps[c], c)):
        rows = sorted((abs(k - F), k, call, px) for k, call, px, vol in chain[code] if vol > 0 and call == (k >= F))
        ivs = []
        for _, k, call, px in rows[:12]:
            v = implied_vol(F, k, call, px, exps[code])
            if v:
                ivs.append(v)
            if len(ivs) == 4:
                return sum(ivs) / 4
    return None


def clock(t):
    """牆上時間 → (要估計的交易日, 從該交易日 15:00 夜盤起算的分鐘數, 夜盤開始的牆上時間)。收盤後就估下一個交易日。"""
    d, hm = t.date(), t.hour * 60 + t.minute + t.second / 60
    n = market.next_open(d) if not market.is_open(d) or hm >= 825 else d
    p = n - market.DAY
    while not market.is_open(p):
        p -= market.DAY
    start = dt.datetime(p.year, p.month, p.day, 15)
    if t >= dt.datetime(n.year, n.month, n.day, 8, 45):
        return n, OPEN + hm - 525, start
    m = (t - start).total_seconds() / 60
    return n, (0 if m < 0 else m if m < NIGHT_END else OPEN), start


def _at(m):
    """時刻 m 的係數：前後兩個檢查點線性內插；最後一個檢查點之後，剩餘空間隨剩餘時間的平方根縮小。"""
    cps = model()["points"]
    if m >= cps[-1]["m"]:
        return cps[-1], cps[-1], 0.0, math.sqrt(max(END - m, 0) / (END - cps[-1]["m"]))
    i = max(j for j, c in enumerate(cps) if c["m"] <= m)
    a, b = cps[i], cps[i + 1]
    return a, b, (m - a["m"]) / (b["m"] - a["m"]), 1.0


def features(m, iv, sofar, gap):
    """剩餘全距的解釋變數：隱含波動、已走幅度（夜盤開始後才有）、與前一交易日相隔的天數（日盤開盤後已反映在價格裡）。"""
    return [1, math.log(iv)] + ([math.log(max(sofar, FLOOR))] if m else []) + ([math.log(gap)] if m <= OPEN else [])


def scale(c, iv, sofar, gap):
    return math.exp(sum(a * b for a, b in zip(c["b"], features(c["m"], iv, sofar, gap))))


def estimate(m, F, iv, sofar, gap=1):
    """回傳剩餘全距中位數與八成區間（點）、觸及機率的參數、已走幅度在歷史同時刻的百分位。sofar：已走全距÷現價；gap：和前一交易日差幾天。"""
    a, b, w, shrink = _at(m)
    mix = lambda f: f(a) * (1 - w) + f(b) * w
    rem = F * shrink * math.exp(mix(lambda c: math.log(scale(c, iv, sofar, gap))))
    q = [rem * math.exp(mix(lambda c, i=i: c["q"][i])) for i in range(3)]
    out = {"scale": rem, "lam": mix(lambda c: c["lam"]), "k": mix(lambda c: c["k"]), "top": mix(lambda c: c["top"]), "low": q[0], "mid": q[1], "high": q[2]}
    if m > 0 and sofar > 0:
        z, qs = sofar / (iv / math.sqrt(252)), [mix(lambda c, i=i: c["so"][i]) for i in range(9)]
        out["pct"] = sum(z > x for x in qs) * 10 + 5           # 落在歷史第幾個十分位（取中點）
        out["typical"] = qs[4] * iv / math.sqrt(252) * F
    return out


def wash(e, dist, kind="back"):
    """停損離現價 dist 點：被掃到的情況中，收盤前又回到現價的比例（back）；休市時設好、開盤直接跳過停損價的比例（gap）。"""
    w = model()["wash"]
    z, xs, ys = abs(dist) / e["scale"] if e["scale"] > 0 else 9, w["z"], w[kind]
    if z <= xs[0]:
        return ys[0]
    for a, b, p, q in zip(xs, xs[1:], ys, ys[1:]):
        if z <= b:
            return p + (q - p) * (z - a) / (b - a)
    return ys[-1]


def touch(e, dist):
    """離現價 dist 點的價位，收盤前被碰到的機率。"""
    if e["scale"] <= 0:
        return float(dist == 0)
    return e["top"] * math.exp(-(abs(dist) / e["scale"] / e["lam"]) ** e["k"])
