"""台灣期貨市場的交易日曆：休市日、交易時段、最後結算日順延。純計算，不碰網路。

內建清單取自證交所公布的開休市日期與歷年實際成交日；server.sync_calendar() 會再用 FinMind 的交易日清單更新
（包含颱風等臨時休市）。清單只列平日的休市日，週末一律休市。
"""
import calendar
import datetime as dt

DAY = dt.timedelta(days=1)
_BUILTIN = """
2022: 0127 0128 0131 0201 0202 0203 0204 0228 0404 0405 0502 0603 0909 1010
2023: 0102 0118 0119 0120 0123 0124 0125 0126 0127 0227 0228 0403 0404 0405 0501 0622 0623 0803 0929 1009 1010
2024: 0101 0206 0207 0208 0209 0212 0213 0214 0228 0404 0405 0501 0610 0724 0725 0917 1002 1003 1010 1031
2025: 0101 0123 0124 0127 0128 0129 0130 0131 0228 0403 0404 0501 0530 0929 1006 1010 1024 1225
2026: 0101 0212 0213 0216 0217 0218 0219 0220 0227 0403 0406 0501 0619 0710 0925 0928 1009 1023 1026 1225
2027: 0101 0202 0203 0204 0205 0208 0209 0210 0301 0405 0406 0430 0609 0915 0928 1011 1025 1224 1231
"""
closed = {dt.date(int(y), int(md[:2]), int(md[2:]))
          for y, days in (ln.split(":") for ln in _BUILTIN.split("\n") if ln) for md in days.split()}


def update(days):
    """days：來源公布的交易日（ISO 字串，連續涵蓋一段期間）。涵蓋範圍內以它為準。回傳是否採用。"""
    global closed
    have = {dt.date.fromisoformat(d) for d in days}
    if len(have) < 100:                                       # 資料不完整，不採用
        return False
    a, b = min(have), max(have)
    span = {a + DAY * i for i in range((b - a).days + 1)}
    off = {d for d in span if d.weekday() < 5} - have
    if len(off) > len(span) * .12:                            # 正常每年約 15～20 天；過多代表來源缺漏
        return False
    closed = {d for d in closed if d not in span} | off
    return True


def is_open(d):
    """d 是不是交易日（有日盤）。"""
    return d.weekday() < 5 and d not in closed


def on_or_after(d):
    while not is_open(d):
        d += DAY
    return d


def next_open(d):
    return on_or_after(d + DAY)


def trade_date(t):
    """牆上時間 → 所屬交易日；14:30 之後與休市日都算下一個交易日。"""
    d = t.date()
    return on_or_after(d + DAY if t.hour * 60 + t.minute >= 870 else d)


def session(t):
    """牆上時間 t 正在交易的時段：'day'、'night' 或 None。夜盤從交易日 15:00 開到隔日 05:00，隔日休市也照開。"""
    hm, d = t.hour * 60 + t.minute, t.date()
    if is_open(d) and 525 <= hm < 825:
        return "day"
    if is_open(d) and hm >= 900 or hm < 300 and is_open(d - DAY):
        return "night"
    return None


def last_session(t):
    """最近一個開過盤的時段（交易中就是目前這一盤）。"""
    now = session(t)
    if now:
        return now
    return "day" if is_open(t.date()) and 825 <= t.hour * 60 + t.minute < 900 else "night"


def session_span(t, kind):
    """最近一次開過的日盤或夜盤（kind：'day'／'night'）的起訖牆上時間。"""
    h, m, mins = (8, 45, 300) if kind == "day" else (15, 0, 840)
    d = t.date()
    while True:
        s = dt.datetime(d.year, d.month, d.day, h, m)
        if is_open(d) and s <= t:
            return s, s + dt.timedelta(minutes=mins)
        d -= DAY


def next_start(t):
    """t 之後最近一次開盤的牆上時間。"""
    d = t.date()
    for i in range(30):
        x = d + DAY * i
        if is_open(x):
            for h, m in ((8, 45), (15, 0)):
                s = dt.datetime(x.year, x.month, x.day, h, m)
                if s > t:
                    return s


def nominal_expiry(code):
    """202611 → 第三個週三；202611W4 → 第四個週三；202611F3 → 第三個週五。未考慮休市。"""
    y, m, suf = int(code[:4]), int(code[4:6]), code[6:]
    wd, n = (2, 3) if not suf else (2 if suf[0] == "W" else 4, int(suf[1:]))
    days = [d for d in calendar.Calendar().itermonthdates(y, m) if d.month == m and d.weekday() == wd]
    return days[min(n, len(days)) - 1]


def expiry(code):
    """最後結算日：遇休市順延到下一個交易日。"""
    return on_or_after(nominal_expiry(code))
