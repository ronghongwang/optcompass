"""黃金參考實作：原樣取自 QFR選股工具/qfr_verify.py 的 compute_qfr，只供對帳測試使用，不給正式流程呼叫。"""


def compute_qfr(
    rows: list[dict],
    core_period: int = 60,
    signal_period: int = 10,
    level1: float = 10.0,
    level2: float = 20.0,
    level3: float = 30.0,
):
    """依規格 §2~§14 逐根計算,回傳跟 rows 等長的欄位字典。"""
    n = len(rows)
    closes = [r["close"] for r in rows]

    q1, q2 = 2, 30
    qf = 2 / (q1 + 1)
    qs = 2 / (q2 + 1)

    core_value = [None] * n
    signal_value = [None] * n

    for t in range(n):
        if t < core_period:
            continue
        q_volatility = sum(abs(closes[i] - closes[i - 1]) for i in range(t - core_period + 1, t + 1))
        q_direction = abs(closes[t] - closes[t - core_period])
        q_ratio = q_direction / q_volatility if q_volatility != 0 else 0
        q_factor = (q_ratio * (qf - qs) + qs) ** 2
        if core_value[t - 1] is None:
            core_value[t] = closes[t]
        else:
            core_value[t] = core_value[t - 1] + q_factor * (closes[t] - core_value[t - 1])

    for t in range(n):
        if t < core_period + signal_period - 1:
            continue
        window = core_value[t - signal_period + 1: t + 1]
        if any(v is None for v in window):
            continue
        signal_value[t] = sum(window) / signal_period

    trend_direction = [None] * n
    market_state = [None] * n
    breakout_state = [None] * n
    previous_bull_high = [None] * n
    previous_bear_low = [None] * n
    previous_bull_high_bar = [None] * n
    previous_bear_low_bar = [None] * n
    range_width_pct = [None] * n
    distance_from_range_pct = [None] * n
    bars_since_breakout = [None] * n
    breakout_distance_pct = [None] * n
    price_position_zone = [None] * n
    price_position_direction = [None] * n
    reverse_cross = [False] * n

    seg_direction = None
    seg_high = None
    seg_low = None
    prev_bull_high = None
    prev_bear_low = None
    prev_bull_high_bar = None
    prev_bear_low_bar = None
    breakout_bar_index = None
    breakout_anchor_open = None
    reverse_breakout_high = None
    reverse_ma_crossed_high = False

    flips = []

    for t in range(n):
        if core_value[t] is None or signal_value[t] is None:
            market_state[t] = "UNKNOWN"
            breakout_state[t] = "NONE"
            continue

        td = "BULL" if core_value[t] > signal_value[t] else "BEAR"

        if seg_direction is None:
            seg_direction = td
            seg_high, seg_low = rows[t]["high"], rows[t]["low"]
        elif td != seg_direction:
            if seg_direction == "BULL":
                prev_bull_high, prev_bull_high_bar = seg_high, t - 1
            else:
                prev_bear_low, prev_bear_low_bar = seg_low, t - 1
            flips.append((rows[t]["date"], td, prev_bull_high, prev_bear_low))
            seg_direction = td
            seg_high, seg_low = rows[t]["high"], rows[t]["low"]
        else:
            seg_high = max(seg_high, rows[t]["high"])
            seg_low = min(seg_low, rows[t]["low"])

        trend_direction[t] = td
        previous_bull_high[t] = prev_bull_high
        previous_bear_low[t] = prev_bear_low
        previous_bull_high_bar[t] = prev_bull_high_bar
        previous_bear_low_bar[t] = prev_bear_low_bar

        close = closes[t]

        if prev_bull_high is None or prev_bear_low is None:
            ms = "UNKNOWN"
        elif prev_bear_low <= close <= prev_bull_high:
            ms = "RANGE"
        elif close > prev_bull_high:
            ms = "TREND_UP"
        elif close < prev_bear_low:
            ms = "TREND_DOWN"
        else:
            ms = "UNKNOWN"
        market_state[t] = ms

        if prev_bull_high is not None and prev_bear_low is not None:
            range_width_pct[t] = (prev_bull_high - prev_bear_low) / prev_bear_low * 100
            if ms == "TREND_UP":
                distance_from_range_pct[t] = (close - prev_bull_high) / prev_bull_high * 100
            elif ms == "TREND_DOWN":
                distance_from_range_pct[t] = (prev_bear_low - close) / prev_bear_low * 100

        bs = "UP" if ms == "TREND_UP" else ("DOWN" if ms == "TREND_DOWN" else "NONE")
        if bs == "NONE":
            breakout_bar_index = None
            breakout_anchor_open = None
        breakout_state[t] = bs

        if t > 0 and prev_bull_high is not None:
            if closes[t] > prev_bull_high and closes[t - 1] <= prev_bull_high:
                breakout_bar_index = t
                bars_since_breakout[t] = 0
                reverse_breakout_high = prev_bull_high
                reverse_ma_crossed_high = False
        if t > 0 and prev_bear_low is not None:
            if closes[t] < prev_bear_low and closes[t - 1] >= prev_bear_low:
                breakout_bar_index = t
                bars_since_breakout[t] = 0

        if breakout_bar_index is not None:
            if t == breakout_bar_index + 1:
                breakout_anchor_open = rows[t]["open"]
            if breakout_anchor_open is not None:
                bars_since_breakout[t] = t - breakout_bar_index
                if bs == "UP":
                    breakout_distance_pct[t] = (close - breakout_anchor_open) / breakout_anchor_open * 100
                elif bs == "DOWN":
                    breakout_distance_pct[t] = (breakout_anchor_open - close) / breakout_anchor_open * 100

        # 逆向穿越採三段式確認：價格先突破前高，QFR 均線再上穿該前高，
        # 最後收盤價由均線上方向下收破。每次突破前高只觸發一次。
        if reverse_breakout_high is not None and t > 0:
            previous_core = core_value[t - 1]
            if (
                not reverse_ma_crossed_high
                and previous_core is not None
                and previous_core <= reverse_breakout_high < core_value[t]
            ):
                reverse_ma_crossed_high = True
            if (
                reverse_ma_crossed_high
                and previous_core is not None
                and closes[t - 1] >= previous_core
                and close < core_value[t]
            ):
                reverse_cross[t] = True
                reverse_breakout_high = None
                reverse_ma_crossed_high = False

        private_distance_pct = (close - core_value[t]) / core_value[t] * 100
        abs_dist = abs(private_distance_pct)
        if abs_dist < level1:
            zone = "UNDER_LEVEL_1"
        elif abs_dist < level2:
            zone = "LEVEL_1_TO_2"
        elif abs_dist < level3:
            zone = "LEVEL_2_TO_3"
        else:
            zone = "OVER_LEVEL_3"
        price_position_zone[t] = zone
        price_position_direction[t] = "ABOVE" if close > core_value[t] else "BELOW"

    return {
        "core_value": core_value,
        "signal_value": signal_value,
        "trend_direction": trend_direction,
        "market_state": market_state,
        "breakout_state": breakout_state,
        "previous_bull_high": previous_bull_high,
        "previous_bear_low": previous_bear_low,
        "previous_bull_high_bar": previous_bull_high_bar,
        "previous_bear_low_bar": previous_bear_low_bar,
        "range_width_pct": range_width_pct,
        "distance_from_range_pct": distance_from_range_pct,
        "bars_since_breakout": bars_since_breakout,
        "breakout_distance_pct": breakout_distance_pct,
        "price_position_zone": price_position_zone,
        "price_position_direction": price_position_direction,
        "reverse_cross": reverse_cross,
        "flips": flips,
    }
