"""QFR 趨勢偵測 — 私有計算引擎（只在後端執行）

分層：
  QFREngine      逐根 K 更新：趨勢基準 → 趨勢方向 → 區段 → 前段高低 → 市場狀態 → 突破 → 價格位置
  detect_events  狀態改變通知（只比對已收完的 K）
  run / public   批次計算與對外輸出

對外輸出（public()）只含狀態、分類與結構價位；趨勢基準值、訊號值、相對基準的精確距離
一律留在引擎內，不進任何 API 回應。
"""
import json
import os
from collections import deque

ENGINE_VERSION = "QFR_ENGINE_1.1"
ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(ROOT, "qfr_config.json")

DEFAULTS = {
    "corePeriod": 60,
    "signalPeriod": 10,
    "positionLevel1Pct": 10.0,
    "positionLevel2Pct": 20.0,
    "positionLevel3Pct": 30.0,
    "breakoutConfirmByClose": True,
    "notifyWhenExitExtremeZone": False,
    "publishTrendLine": False,   # 是否對外輸出可畫圖的趨勢線數值（規格 49 節方案 B）；預設不輸出
}

ZONES = ("UNDER_LEVEL_1", "LEVEL_1_TO_2", "LEVEL_2_TO_3", "OVER_LEVEL_3")


def validate(p):
    if not (isinstance(p["corePeriod"], int) and p["corePeriod"] >= 2):
        raise ValueError("corePeriod 必須是 2 以上的整數")
    if not (isinstance(p["signalPeriod"], int) and p["signalPeriod"] >= 1):
        raise ValueError("signalPeriod 必須是 1 以上的整數")
    if not 0 < p["positionLevel1Pct"] < p["positionLevel2Pct"] < p["positionLevel3Pct"]:
        raise ValueError("價格位置參數必須符合 0 < Level1 < Level2 < Level3")
    return p


def load_params(timeframe, symbol=None, market=None, path=CONFIG):
    """參數由設定檔管理，覆寫順序：default → markets → timeframes → symbols。"""
    cfg = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    p = dict(DEFAULTS)
    p.update(cfg.get("default") or {})
    for group, key in (("markets", market), ("timeframes", timeframe), ("symbols", symbol)):
        if key is not None:
            p.update((cfg.get(group) or {}).get(str(key)) or {})
    p["parameterVersion"] = cfg.get("parameterVersion", "PARAM_SET_DEFAULT")
    return validate(p)


def warmup_bars(p):
    return max(300, p["corePeriod"] * 5)


def classify_position(distance_pct, p):
    """相對趨勢基準的距離（%）→ (區間代碼, 上方／下方)。"""
    a = abs(distance_pct)
    zone = (ZONES[0] if a < p["positionLevel1Pct"] else ZONES[1] if a < p["positionLevel2Pct"]
            else ZONES[2] if a < p["positionLevel3Pct"] else ZONES[3])
    return zone, ("ABOVE" if distance_pct > 0 else "BELOW")


def market_state(close, bull_high, bear_low):
    if bull_high is None or bear_low is None:
        return "UNKNOWN"
    if bear_low <= close <= bull_high:
        return "RANGE"
    if close > bull_high:
        return "TREND_UP"
    if close < bear_low:
        return "TREND_DOWN"
    return "UNKNOWN"


class QFREngine:
    """逐根 K 遞增計算，行為與黃金參考實作（tests/qfr_golden.py）逐根一致。
    同一組 K 線，一次整批跑與一根一根跑的結果相同。K 棒格式：(timestamp, open, high, low, close)。"""

    FAST, SLOW = 2 / (2 + 1), 2 / (30 + 1)

    def __init__(self, params):
        self.p = validate(dict(params))
        self.i = -1
        self._closes = deque(maxlen=self.p["corePeriod"] + 1)
        self._core = self._prev_core = None
        self._cores = deque(maxlen=self.p["signalPeriod"])
        self._signal = None
        self.direction = None
        self.seg_high = self.seg_low = None
        self.bull_high = self.bear_low = None
        self.prev_close = None
        self.breakout_i = self.anchor_open = None
        self._rev_high = None            # 逆向穿越：追蹤中的突破前高
        self._rev_crossed = False        # 逆向穿越：趨勢基準是否已上穿該前高

    # ---- 趨勢基準與訊號（私有） ----
    def _update_core(self, close):
        n = self.p["corePeriod"]
        self._closes.append(close)
        self._prev_core = self._core
        if len(self._closes) <= n:
            return
        c = self._closes
        path = sum(abs(c[k] - c[k - 1]) for k in range(1, n + 1))
        eff = abs(close - c[0]) / path if path != 0 else 0
        alpha = (eff * (self.FAST - self.SLOW) + self.SLOW) ** 2
        self._core = close if self._core is None else self._core + alpha * (close - self._core)
        self._cores.append(self._core)
        if len(self._cores) == self._cores.maxlen:
            self._signal = sum(self._cores) / len(self._cores)

    def _blank(self, ts):
        return {"timestamp": ts, "barIndex": self.i, "marketState": "UNKNOWN", "trendDirection": None, "turn": "NONE",
                "breakoutState": "NONE", "breakoutEvent": "NONE", "breakoutLevel": None, "reverseCross": False,
                "rangeHigh": None, "rangeLow": None, "rangeWidthPct": None, "distanceFromRangePct": None,
                "barsSinceBreakout": None, "breakoutDistancePct": None, "rawBreakoutReturnPct": None,
                "pricePositionZone": None, "pricePositionDirection": None}

    def update(self, candle):
        ts, o, h, l, c = candle[:5]
        self.i += 1
        pc = self.prev_close
        self.prev_close = c
        self._update_core(c)
        out = self._blank(ts)
        if self._core is None or self._signal is None:
            return out

        # 趨勢方向、區段、前段高低：翻轉時先封存舊段，再用當根開始新段
        td = "BULL" if self._core > self._signal else "BEAR"
        if self.direction is None:
            self.seg_high, self.seg_low = h, l
        elif td != self.direction:
            if self.direction == "BULL":
                self.bull_high = self.seg_high
            else:
                self.bear_low = self.seg_low
            out["turn"] = "TURN_BULL" if td == "BULL" else "TURN_BEAR"
            self.seg_high, self.seg_low = h, l
        else:
            self.seg_high, self.seg_low = max(self.seg_high, h), min(self.seg_low, l)
        self.direction = td
        hi, lo = self.bull_high, self.bear_low

        # 市場狀態（翻轉當根就用更新後的前段高低）
        ms = market_state(c, hi, lo)
        if hi is not None and lo is not None:
            out["rangeWidthPct"] = (hi - lo) / lo * 100
            if ms == "TREND_UP":
                out["distanceFromRangePct"] = (c - hi) / hi * 100
            elif ms == "TREND_DOWN":
                out["distanceFromRangePct"] = (lo - c) / lo * 100

        # 突破狀態由市場狀態推導；回到區間就清掉錨點
        bs = "UP" if ms == "TREND_UP" else "DOWN" if ms == "TREND_DOWN" else "NONE"
        if bs == "NONE":
            self.breakout_i = self.anchor_open = None

        # 突破事件（單根）：預設收盤確認
        by_close = self.p["breakoutConfirmByClose"]
        if pc is not None and hi is not None and (c if by_close else h) > hi and pc <= hi:
            self.breakout_i = self.i
            out["barsSinceBreakout"], out["breakoutEvent"], out["breakoutLevel"] = 0, "UP", hi
            self._rev_high, self._rev_crossed = hi, False
        if pc is not None and lo is not None and (c if by_close else l) < lo and pc >= lo:
            self.breakout_i = self.i
            out["barsSinceBreakout"], out["breakoutEvent"], out["breakoutLevel"] = 0, "DOWN", lo

        if self.breakout_i is not None:
            if self.i == self.breakout_i + 1:
                self.anchor_open = o      # 突破後下一根的開盤價＝距離起算點
            if self.anchor_open is not None:
                out["barsSinceBreakout"] = self.i - self.breakout_i
                raw = (c - self.anchor_open) / self.anchor_open * 100
                if bs != "NONE":
                    out["rawBreakoutReturnPct"] = raw
                    out["breakoutDistancePct"] = raw if bs == "UP" else (self.anchor_open - c) / self.anchor_open * 100

        # 逆向穿越（三段式）：收盤突破前高 → 趨勢基準上穿該前高 → 收盤由基準上方跌到下方
        if self._rev_high is not None and pc is not None and self._prev_core is not None:
            if not self._rev_crossed and self._prev_core <= self._rev_high < self._core:
                self._rev_crossed = True
            if self._rev_crossed and pc >= self._prev_core and c < self._core:
                out["reverseCross"] = True
                self._rev_high, self._rev_crossed = None, False

        zone, _ = classify_position((c - self._core) / self._core * 100, self.p)
        out.update(marketState=ms, trendDirection=td, breakoutState=bs, rangeHigh=hi, rangeLow=lo,
                   pricePositionZone=zone, pricePositionDirection="ABOVE" if c > self._core else "BELOW")
        return out

    def private_core(self):
        """僅供後端研究、測試與內部圖表；不得直接接到公開 API。"""
        return {"coreValue": self._core, "signalValue": self._signal}


def ready(state):
    return bool(state) and state["trendDirection"] is not None and state["marketState"] != "UNKNOWN"


def detect_events(prev, cur, symbol, timeframe, params=DEFAULTS):
    """狀態改變才產生事件；初始化完成前不通知。prev、cur 都必須是已收完的 K。"""
    if not ready(prev) or not ready(cur):
        return []
    out = []

    def add(kind, pv, cv):
        out.append({
            "eventId": f"{symbol}:{timeframe}:{kind}:{cv}:{cur['timestamp']}",
            "symbol": symbol, "timeframe": timeframe, "timestamp": cur["timestamp"],
            "eventType": kind, "previousValue": pv, "currentValue": cv,
            "snapshot": {k: cur[k] for k in ("marketState", "trendDirection", "breakoutState", "barsSinceBreakout",
                                             "breakoutDistancePct", "pricePositionZone")},
        })

    for key, kind in (("marketState", "MARKET_STATE_CHANGE"), ("trendDirection", "TREND_DIRECTION_CHANGE"),
                      ("breakoutState", "BREAKOUT_STATE_CHANGE")):
        if prev[key] != cur[key]:
            add(kind, prev[key], cur[key])
    top = ZONES[3]
    if prev["pricePositionZone"] != top and cur["pricePositionZone"] == top:
        add("EXTREME_POSITION_ENTER", prev["pricePositionZone"], top)
    elif params.get("notifyWhenExitExtremeZone") and prev["pricePositionZone"] == top and cur["pricePositionZone"] != top:
        add("EXTREME_POSITION_EXIT", top, cur["pricePositionZone"])
    return out


def run(candles, params, symbol, timeframe):
    """整批計算（candles 必須全部是已收完的 K）。回傳 (逐根狀態, 事件)。"""
    eng = QFREngine(params)
    states, events, prev = [], [], None
    for c in candles:
        s = eng.update(c)
        if params.get("publishTrendLine"):
            s["_line"] = eng.private_core()["coreValue"]
        events += detect_events(prev, s, symbol, timeframe, params)
        states.append(s)
        prev = s
    return states, events


_MS = {"UNKNOWN": 0, "RANGE": 1, "TREND_UP": 2, "TREND_DOWN": 3}
_DIR = {None: 0, "BULL": 1, "BEAR": 2}
_r = lambda v, n=2: None if v is None else round(v, n)


def _changes(states):
    rows, prev = [], None
    for s in states:
        if not s["trendDirection"]:
            continue
        key = [_MS[s["marketState"]], _DIR[s["trendDirection"]], s["rangeHigh"], s["rangeLow"],
               ZONES.index(s["pricePositionZone"])]
        if key != prev:
            rows.append([s["timestamp"]] + key)
            prev = key
    return rows


def public(states, events, params, symbol, timeframe, max_events=200):
    """對外輸出。只放狀態、分類與結構價位，不含趨勢基準、訊號與精確相對距離。"""
    last = states[-1] if states else None
    state = None
    if last:
        state = {
            "symbol": symbol, "timeframe": timeframe, "timestamp": last["timestamp"],
            "market_state": last["marketState"], "trend_direction": last["trendDirection"],
            "breakout_state": last["breakoutState"],
            "range_width_pct": _r(last["rangeWidthPct"]), "distance_from_range_pct": _r(last["distanceFromRangePct"]),
            "bars_since_breakout": last["barsSinceBreakout"], "breakout_distance_pct": _r(last["breakoutDistancePct"]),
            "price_position_zone": last["pricePositionZone"], "price_position_direction": last["pricePositionDirection"],
            "range_high": last["rangeHigh"], "range_low": last["rangeLow"],
        }
    return {
        "symbol": symbol, "timeframe": timeframe, "ready": ready(last),
        "state": state,
        "position_levels": [params["positionLevel1Pct"], params["positionLevel2Pct"], params["positionLevel3Pct"]],
        # 圖表用：[時間, 市場狀態, 趨勢方向, 前段關鍵高點, 前段關鍵低點, 價格位置區間]，只在內容改變的那一根輸出，其間沿用前一筆
        "bars": _changes(states),
        "breakouts": [[s["timestamp"], s["breakoutEvent"], s["breakoutLevel"]] for s in states if s["breakoutEvent"] != "NONE"],
        "reverse_cross": [s["timestamp"] for s in states if s["reverseCross"]],
        # 只有設定檔開啟 publishTrendLine 才有內容：[時間, 可畫圖用的趨勢線數值]
        "trend_line": [[s["timestamp"], round(s["_line"], 2)] for s in states
                       if s.get("_line") is not None and s["trendDirection"]] if params.get("publishTrendLine") else None,
        "events": [{k: e[k] for k in ("eventId", "timestamp", "eventType", "previousValue", "currentValue")}
                   for e in events[-max_events:]],
        "engine_version": ENGINE_VERSION, "parameter_version": params.get("parameterVersion"),
    }
