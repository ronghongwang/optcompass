"""劇本引擎：60 分 QFR 定方向、部位集中區定價位、5 分 K 找觸發。即時追蹤與回測共用這一份。

純計算，不碰網路與資料庫。規則在看到回測結果之前就寫定（RULES_VERSION），要改規則就升版重跑，
不要對著結果微調。

時間序：盤後籌碼公布後，一個交易日（夜盤＋次日日盤）只用同一組籌碼價位；每根 5 分 K 收完才判斷，
下一根開盤才進場；60 分方向只用當時已收完的 K。
"""
RULES_VERSION = "PLAYBOOK_2"      # 2：部位集中區改為只取價外側、結算日遇休市順延；進出場規則不變
NAMES = {"breakout": "順勢突破", "pullback": "順勢拉回", "edge": "區間邊緣", "fakeout": "假突破"}
BAR = 300                 # 觸發週期（秒）
CONFIRM_SEC = 900         # 盤中力道取最近 15 分鐘
COST_POINTS = 2.5         # 來回手續費約 0.5 點＋兩邊各 1 點滑價
COST_RATE = 0.00004       # 期交稅十萬分之二 × 買賣兩次


def cost(price):
    return COST_POINTS + price * COST_RATE


def next_wall(strikes, wall, F, side, near=0.08):
    """wall 之外、現價 ±8% 內未平倉最大的下一個集中區。strikes：{履約價: 該側未平倉}。"""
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
        self.broken = False       # 本日是否曾收在集中區外（區分「區間邊緣」與「假突破」）
        self.level = self.target = self.confirm = None
        self.entry = self.entry_ts = self.trigger_ts = None
        self.exit = self.exit_ts = None
        self.stop_next = False

    # 以多方座標描述：far＝目標側的集中區（多方看 Call），near＝防守側的集中區（多方看 Put）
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


# ---------- 價位追蹤：只描述價格與價位的關係，不帶方向建議 ----------
def day_levels(F, cw, pw, sd, tt, tb, oi):
    """一個交易日固定不變的價位。oi：{"C": {履約價: 未平倉}, "P": {…}}。即時與回測共用。"""
    return {"F": F, "cw": cw, "pw": pw, "sd": sd, "tt": tt, "tb": tb,
            "cw2": next_wall(oi["C"], cw, F, 1), "pw2": next_wall(oi["P"], pw, F, -1)}


class Watch:
    """逐根收完的 5 分 K 判斷每個價位：到價 touch（進到容許距離內）、收盤越過 cross、越過後收回 back。每個價位每種各一次。"""

    def __init__(self, lv):
        self.lv, self.items, self.prev = lv, {}, None
        for name, p in (("Call 集中區", lv["cw"]), ("Put 集中區", lv["pw"]), ("第二 Call 集中區", lv["cw2"]),
                        ("第二 Put 集中區", lv["pw2"]), ("盤後 +1σ", lv["F"] + lv["sd"] if lv["sd"] else None),
                        ("盤後 −1σ", lv["F"] - lv["sd"] if lv["sd"] else None)):
            self._add(name, p)
        self.fixed = set(self.items)

    def _add(self, name, price):
        if price is None:
            return None
        it = self.items.setdefault(price, {"price": price, "names": [], "side": 0, "base": 0, "status": "far", "done": []})
        if name not in it["names"]:
            it["names"].append(name)
        return price

    def on_bar(self, bar, q):
        """回傳這根 K 發生的事：[{kind, price, name, up, ts, close}]。ts 是這根 K 的收盤時間。"""
        ts, o, h, l, c = bar[:5]
        active, out = set(self.fixed), []
        if q:
            active |= {self._add("60 分關鍵高點", q["rangeHigh"]), self._add("60 分關鍵低點", q["rangeLow"])}
        for p, it in self.items.items():
            it["active"] = p in active or "cross" in it["done"]    # QFR 換了新價位後，舊價位沒被越過就不再追蹤
            if not it["side"] and self.prev is not None and self.prev != p:
                it["side"] = it["base"] = 1 if self.prev > p else -1
            if not it["active"] or not it["side"]:
                continue
            now, kind = (1 if c > p else -1 if c < p else it["side"]), None
            if now != it["side"]:
                it["side"] = now
                kind = "back" if now == it["base"] else "cross"
                it["status"] = kind
            elif it["side"] == it["base"] and "cross" not in it["done"]:
                dip = (l if now > 0 else h) - p             # 從所在的一側往價位最深走到哪
                if now * dip <= self.lv["tt"]:
                    kind = it["status"] = "touch"
                elif it["status"] != "touch":
                    it["status"] = "near" if abs(c - p) <= 2 * self.lv["tb"] else "far"
            if kind and kind not in it["done"]:
                it["done"].append(kind)
                out.append({"kind": kind, "price": p, "name": "／".join(it["names"]), "up": now > 0,
                            "ts": ts + BAR, "close": c, "ext": l if now > 0 else h})
        self.prev = c
        return out


class Day:
    """一個交易日的完整追蹤：八組劇本＋價位。從第一根 K 依序餵入，結果只由輸入決定，重啟後重算會得到相同結果。"""

    def __init__(self, lv, use_qfr=True):
        self.setups = setups(lv, use_qfr) if lv["cw"] > lv["pw"] else []   # Call 集中區不高於 Put 集中區就沒有區間可言
        self.watch, self.log, self.alerts, self._near = Watch(lv), [], [], set()

    def _note(self, p, stage, ts, price):
        self.log.append({"kind": p.kind, "side": p.side, "stage": stage, "outcome": p.state, "ts": ts, "price": price,
                         "level": p.level, "target": p.target, "confirm": p.confirm, "entry": p.entry})

    def on_bar(self, bar, q, flow=None):
        for p in self.setups:
            new = p.on_bar(bar, q, flow)
            if new == "TRIGGERED":
                self._note(p, "trigger", p.trigger_ts, bar[4])
            elif new == "NEAR" and id(p) not in self._near:
                self._near.add(id(p))
                self._note(p, "near", bar[0] + BAR, bar[4])
            elif p.exit is not None and new:
                self._note(p, "exit", p.exit_ts, p.exit)
        self.alerts += self.watch.on_bar(bar, q)

    def finish(self, ts, close):
        for p in self.setups:
            held = p.state == "TRIGGERED"
            p.finish(ts, close)
            if held:                                  # 最後一根才觸發的沒有進場，狀態回到 WAIT
                self._note(p, "exit", ts, close)

    def trades(self):
        return [r for r in (p.result() for p in self.setups) if r]
