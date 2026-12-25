"""FinMind 即時快照：python3 -m unittest tests.test_finmind"""
import datetime as dt
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import market
import server as S

T = dt.datetime.fromisoformat
NIGHT = (T("2026-12-24 15:00"), T("2026-12-25 05:00"))


def row(sid, date, vol=5, close=30.0, chg=-59.0):
    return {"options_id": sid, "date": date, "total_volume": vol, "close": close, "change_price": chg, "buy_price": 29.5, "sell_price": 31.5}


class Snapshot(unittest.TestCase):
    def test_contract_codes(self):
        for code, sid in (("202701", "TXO45000A7"), ("202612F4", "TXY39000L6"), ("202612W5", "TX540000L6"), ("202701F1", "TXU34000A7"), ("202701W1", "TX136500A7")):
            self.assertEqual(S.opt_key(sid)[:3], S.opt_series(code), code)
        self.assertEqual(S.opt_key("TX136500M7"), ("TX1", 1, "7", 36500.0, "P"))
        self.assertIsNone(S.opt_key("TXFR1"))

    def test_only_this_session(self):
        rows = [row("TXY39000L6", "2026-12-25 04:59:31.000"), row("TXY38000X6", "2026-12-24 13:40:00.000"),
                row("TXY37000X6", "2026-12-25 08:30:00.000", vol=0, close=0.0, chg=0.0), row("TXO39000A7", "2026-12-25 04:00:00.000")]
        self.assertEqual(S.snap_quotes(rows, "202612F4", NIGHT), [[39000.0, "C", 30.0, 29.5, 31.5, 5, 89.0]])

    def test_session_span(self):
        self.assertEqual(market.session_span(T("2026-12-25 14:00"), "night"), NIGHT)
        self.assertEqual(market.session_span(T("2026-12-25 14:00"), "day"), (T("2026-12-24 08:45"), T("2026-12-24 13:45")))
        self.assertEqual(market.session_span(T("2026-12-28 08:46"), "day")[0], T("2026-12-28 08:45"))

    def test_fallback(self):
        good, empty, mis = {"fut": {"last": 1}}, {"fut": None}, {"fut": {"last": 2}}
        off = RuntimeError("離線")
        with mock.patch.dict(os.environ, FINMIND_TOKEN="x"):
            for fm, ex, want in ((good, off, good), (off, mis, mis), (empty, mis, mis), (empty, off, empty)):
                kw = [{"side_effect": v} if isinstance(v, Exception) else {"return_value": v} for v in (fm, ex)]
                with mock.patch.object(S, "finmind_live", **kw[0]), mock.patch.object(S, "mis_live", **kw[1]):
                    self.assertIs(S.fetch_live("202701", 1), want)
            with mock.patch.object(S, "finmind_live", side_effect=off), mock.patch.object(S, "mis_live", side_effect=off):
                self.assertRaises(RuntimeError, S.fetch_live, "202701", 1)


if __name__ == "__main__":
    unittest.main()
