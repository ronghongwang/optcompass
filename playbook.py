"""劇本引擎：60 分 QFR 定方向、籌碼牆定價位、5 分 K 找觸發。即時追蹤與回測共用這一份。

純計算，不碰網路與資料庫。規則在看到回測結果之前就寫定（RULES_VERSION），要改規則就升版重跑，
不要對著結果微調。

時間序：盤後籌碼公布後，一個交易日（夜盤＋次日日盤）只用同一組籌碼價位；每根 5 分 K 收完才判斷，
下一根開盤才進場；60 分方向只用當時已收完的 K。
"""
RULES_VERSION = "PLAYBOOK_1"
NAMES = {"breakout": "順勢突破", "pullback": "順勢拉回", "edge": "區間邊緣", "fakeout": "假突破"}
BAR = 300                 # 觸發週期（秒）
CONFIRM_SEC = 900         # 盤中力道取最近 15 分鐘
COST_POINTS = 2.5         # 來回手續費約 0.5 點＋兩邊各 1 點滑價
COST_RATE = 0.00004       # 期交稅十萬分之二 × 買賣兩次


def cost(price):
    return COST_POINTS + price * COST_RATE


def next_wall(strikes, wall, F, side, near=0.08):
    """wall 之外、現價 ±8% 內未平倉最大的下一道牆。strikes：{履約價: 該側未平倉}。"""
    pool = [k for k, oi in strikes.items() if oi and side * (k - wall) > 0 and abs(k - F) <= F * near]
    return max(pool, key=lambda k: (strikes[k], -abs(k - wall))) if pool else None


class Setup:
    """單一劇本、單一方向、單一交易日的狀態機。side=+1 多、-1 空。

    待命 WAIT → 接近 NEAR → 觸發 TRIGGERED → 達標 TARGET／失效 STOPPED／逾時 TIMEOUT
    一個交易日最多觸發一次。confirm 是觸發當下盤中力道是否同向的註記，不影響進場。
    """

    def __init__(self, kind, side, lv, use_qfr=True):
        self.kind, self.side, self.lv, self.use_qfr = kind, side, lv, use_qfr
        self.state = "WAIT"
        self.prev = None          # 前一根 5 分收盤
        self.broken = False       # 本日是否曾收在牆外（區分「區間邊緣」與「假突破」）
        self.level = self.target = self.confirm = None
        self.entry = self.entry_ts = self.trigger_ts = None
        self.exit = self.exit_ts = None
        self.stop_next = False

    # 以多方座標描述：far＝目標側的牆（多方看 Call 牆），near＝防守側的牆（多方看 Put 牆）
    def _walls(self):
        lv = self.lv
        return (lv["cw"], lv["pw"]) if self.side > 0 else (lv["pw"], lv["cw"])

    def _direction_ok(self, q):
        if not self.use_qfr:
            return True
        if not q:
            return False
        want = "RANGE" if self.kind in ("edge", "fakeout") else ("TREND_UP" if self.side > 0 else "TREND_DOWN")
        return q["marketState"] == want

    def _candidates(self, q):
        far, near = self._walls()
        if self.kind == "breakout":
            return [far]
        if self.kind == "pullback":
            key = q and q["rangeHigh" if self.side > 0 else "rangeLow"]
            return [near] + ([key] if key else [])
        return [near]

    def _fires(self, L, o, h, l, c):
        s, tt = self.side, self.lv["tt"]
        gap, dip = s * (c - L), s * ((l if s > 0 else h) - L)   # 收盤在價位哪一側、最深回測到哪
        pg = None if self.prev is None else s * (self.prev - L)
        if pg is None:
            return False
        if self.kind == "breakout":
            return pg <= 0 < gap
        if self.kind == "pullback":
            return pg > 0 and dip <= tt and gap > 0
        if self.kind == "edge":
            return not self.broken and pg > 0 and dip <= tt and gap > 0
        return self.broken and pg <= 0 < gap

    def _target(self, price):
        """目標價；沒有合理目標時回傳 None（順勢突破可無目標，其餘不進場）。"""
        s, lv = self.side, self.lv
        far, near = self._walls()
        if self.kind == "breakout":
            c = [lv["cw2"] if s > 0 else lv["pw2"], lv["F"] + s * lv["sd"] if lv["sd"] else None]
        elif self.kind == "pullback":
            c = [far]
        else:
            c = [(far + near) / 2]
        c = [x for x in c if x is not None and s * (x - price) > lv["tb"]]
        return min(c, key=lambda x: s * x) if c else None

    def on_bar(self, bar, q, flow=None):
        """餵一根收完的 5 分 K（ts, o, h, l, c）、當時的 60 分 QFR 狀態、近 15 分鐘多空力道。回傳新狀態或 None。"""
        ts, o, h, l, c = bar[:5]
        s, before = self.side, self.state
        if self.state == "TRIGGERED":
            if self.entry is None:
                self.entry, self.entry_ts = o, ts
            if self.stop_next:
                self._close("STOPPED", o, ts)
            elif self.target is not None and s * ((h if s > 0 else l) - self.target) >= 0:
                self._close("TARGET", o if s * (o - self.target) > 0 else self.target, ts)
            elif s * (c - self.level) < 0:
                self.stop_next = True         # 收盤失效，下一根開盤出場
        elif self.state in ("WAIT", "NEAR"):
            if self._direction_ok(q):
                for L in self._candidates(q):
                    if self._fires(L, o, h, l, c):
                        t = self._target(c)
                        if t is None and self.kind != "breakout":
                            continue
                        self.state, self.level, self.target, self.trigger_ts = "TRIGGERED", L, t, ts + BAR
                        self.confirm = None if flow is None else flow * s > 0
                        break
                else:
                    near = any(abs(c - L) <= 2 * self.lv["tb"] for L in self._candidates(q))
                    self.state = "NEAR" if near else "WAIT"
            else:
                self.state = "WAIT"
            if s * (c - self._walls()[1]) < 0:
                self.broken = True
        self.prev = c
        return self.state if self.state != before else None

    def finish(self, ts, close):
        """交易日結束仍持有就以最後收盤價出場。"""
        if self.state == "TRIGGERED":
            if self.entry is None:
                self.state = "WAIT"           # 最後一根才觸發，沒有下一根可進場
            else:
                self._close("TIMEOUT", close, ts)

    def _close(self, state, price, ts):
        self.state, self.exit, self.exit_ts = state, price, ts

    def result(self):
        if self.exit is None:
            return None
        pts = self.side * (self.exit - self.entry) - cost(self.entry)
        return {"kind": self.kind, "side": self.side, "trigger_ts": self.trigger_ts, "entry_ts": self.entry_ts,
                "entry": self.entry, "exit_ts": self.exit_ts, "exit": self.exit, "outcome": self.state,
                "level": self.level, "target": self.target, "confirm": self.confirm,
                "points": pts, "pct": pts / self.entry * 100}


def setups(lv, use_qfr=True):
    return [Setup(k, s, lv, use_qfr) for k in NAMES for s in (1, -1)]


def exit_path(bars, i, side, stop_dist, target_dist):
    """對照組：從第 i 根開盤進場，用同樣的停損與目標距離（比例）與同一套出場規則。回傳淨報酬 %。"""
    e = bars[i][1]
    stop, tgt = e * (1 - side * stop_dist), None if target_dist is None else e * (1 + side * target_dist)
    out, leave = bars[-1][4], False
    for b in bars[i:]:
        if leave:
            out = b[1]
            break
        if tgt is not None and side * ((b[2] if side > 0 else b[3]) - tgt) >= 0:
            out = b[1] if side * (b[1] - tgt) > 0 else tgt
            break
        leave = side * (b[4] - stop) < 0
    return (side * (out - e) - cost(e)) / e * 100
