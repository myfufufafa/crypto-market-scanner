"""Offline unit tests for crypto-market-scanner.

All tests use synthetic candles — no network, no API keys, no live data.
Run:  python -m unittest discover -s tests -v
"""

import math
import unittest

from crypto_market_scanner.analyze import (
    analyze_coin, btc_regime, build_signal, long_watchlist, top_gainers,
)
from crypto_market_scanner.indicators import (
    atr_last, ema_last, ema_series, fmt, macd_last, nearest_level,
    pct, rsi_last, swing_levels,
)


def make_candles(n, start=100.0, step=0.0, spread=1.0, vol=1000.0):
    """Synthetic candles: close drifts by ``step`` per bar; high/low
    bracket the close by ``spread``; volume constant."""
    out = []
    price = start
    for i in range(n):
        price += step
        out.append({"t": i, "o": price - step, "h": price + spread,
                    "l": price - spread, "c": price, "v": vol})
    return out


def flat_candles(n, price=100.0):
    return [{"t": i, "o": price, "h": price + 0.5, "l": price - 0.5,
             "c": price, "v": 1000.0} for i in range(n)]


def hl_ctx(funding_h=0.0, oi=1000.0):
    return {"funding_h": funding_h, "oi": oi}


class TestIndicators(unittest.TestCase):
    def test_ema_flat_series_converges_to_price(self):
        closes = [100.0] * 30
        self.assertAlmostEqual(ema_last(closes, 10), 100.0, places=6)

    def test_ema_too_few_bars_returns_none(self):
        self.assertIsNone(ema_last([1.0, 2.0, 3.0], 10))
        self.assertEqual(ema_series([1.0, 2.0], 10), [None, None])

    def test_ema_rising_series_below_last_close(self):
        closes = [100.0 + i for i in range(30)]
        e = ema_last(closes, 10)
        self.assertLess(e, closes[-1])
        self.assertGreater(e, closes[0])

    def test_rsi_all_gains_is_100(self):
        closes = [100.0 + i for i in range(30)]
        self.assertAlmostEqual(rsi_last(closes), 100.0, places=6)

    def test_rsi_all_losses_is_0(self):
        closes = [130.0 - i for i in range(30)]
        self.assertAlmostEqual(rsi_last(closes), 0.0, places=6)

    def test_rsi_flat_is_50(self):
        self.assertAlmostEqual(rsi_last([100.0] * 30), 50.0, places=6)

    def test_rsi_too_few_bars_returns_none(self):
        self.assertIsNone(rsi_last([100.0] * 10))

    def test_macd_accelerating_series_positive_histogram(self):
        # An accelerating rise keeps MACD above its signal line.
        closes = [100.0 + 0.02 * i * i for i in range(60)]
        m = macd_last(closes)
        self.assertIsNotNone(m)
        self.assertGreater(m[2], 0)

    def test_macd_linear_series_histogram_near_zero(self):
        # A perfectly linear rise: MACD converges to a constant, so the
        # histogram tends to zero. (This is correct MACD behaviour, not a bug.)
        closes = [100.0 + 0.5 * i for i in range(60)]
        m = macd_last(closes)
        self.assertIsNotNone(m)
        self.assertAlmostEqual(m[2], 0.0, places=9)

    def test_macd_too_few_bars_returns_none(self):
        self.assertIsNone(macd_last([100.0] * 20))

    def test_atr_constant_range(self):
        # True range is 2.0 every bar (h-l = 2, prev close inside range).
        candles = [{"t": i, "o": 100.0, "h": 101.0, "l": 99.0,
                    "c": 100.0, "v": 1.0} for i in range(30)]
        self.assertAlmostEqual(atr_last(candles), 2.0, places=6)

    def test_atr_too_few_bars_returns_none(self):
        self.assertIsNone(atr_last(make_candles(5)))

    def test_swing_levels_pivots(self):
        candles = make_candles(60, start=100.0, step=0.5, spread=1.0)
        sw = swing_levels(candles, 50)
        self.assertGreater(sw["res_lookback"], sw["sup_lookback"])
        self.assertEqual(len(sw["pivot_highs"]), 0)  # monotone rise: no pivots

    def test_nearest_level(self):
        self.assertEqual(nearest_level(100, [90, 95, 105, 110], "above"), 105)
        self.assertEqual(nearest_level(100, [90, 95, 105, 110], "below"), 95)
        self.assertIsNone(nearest_level(100, [90, 95], "above"))
        self.assertIsNone(nearest_level(100, [], "below"))

    def test_fmt_and_pct(self):
        self.assertEqual(fmt(None), "UNKNOWN")
        self.assertEqual(fmt(1234.567), "1,234.57")
        self.assertEqual(fmt(0.000123456), "0.00012346")
        self.assertEqual(pct(None), "UNKNOWN")
        self.assertEqual(pct(0.05), "+5.00%")


def sawtooth_candles(n, start=100.0, drift=0.3, amp=2.0, falling=False):
    """Rising (or falling) trend with a sine wobble, so RSI stays in the
    healthy middle band instead of saturating at 100/0. Volume is higher
    on bars that move with the trend (like real markets)."""
    out = []
    prev = start
    for i in range(n):
        move = drift + amp * (math.sin((i + 1) * 0.7) - math.sin(i * 0.7))
        close = prev + (-move if falling else move)
        with_trend = (close > prev) if not falling else (close < prev)
        out.append({"t": i, "o": prev, "h": max(prev, close) + 1.0,
                    "l": min(prev, close) - 1.0, "c": close,
                    "v": 1500.0 if with_trend else 800.0})
        prev = close
    return out


class TestAnalyzeCoin(unittest.TestCase):
    def test_strong_uptrend_scores_long(self):
        # Sawtooth uptrend: trend stack (+2) + RSI window (+1) + 1H
        # confirmation (+1) = 4; the sine wobble leaves MACD histogram
        # slightly negative at the final bar, so the other side takes
        # that point. End-to-end the analysis still yields a LOW LONG.
        c4 = sawtooth_candles(250, start=100.0, drift=0.2, amp=1.5)
        c1 = sawtooth_candles(250, start=100.0, drift=0.2, amp=1.5)
        a = analyze_coin("TEST", c4, c1, hl_ctx())
        self.assertEqual(a["long_score"], 4)
        self.assertLess(a["short_score"], a["long_score"])
        self.assertGreater(a["price"], a["ema20_4h"])
        self.assertGreater(a["rsi4"], 30)
        self.assertLess(a["rsi4"], 70)
        sig = build_signal(a, None, hl_ctx(), {})
        self.assertEqual(sig["direction"], "LONG")
        self.assertEqual(sig["confidence"], "LOW")

    def test_strong_downtrend_scores_short(self):
        c4 = sawtooth_candles(250, start=200.0, drift=0.2, amp=1.5, falling=True)
        c1 = sawtooth_candles(250, start=200.0, drift=0.2, amp=1.5, falling=True)
        a = analyze_coin("TEST", c4, c1, hl_ctx())
        self.assertEqual(a["short_score"], 4)
        self.assertLess(a["long_score"], a["short_score"])
        sig = build_signal(a, None, hl_ctx(), {})
        self.assertEqual(sig["direction"], "SHORT")
        self.assertEqual(sig["confidence"], "LOW")

    def test_flat_market_scores_low_both_sides(self):
        c4 = flat_candles(250)
        c1 = flat_candles(250)
        a = analyze_coin("TEST", c4, c1, hl_ctx())
        self.assertLess(a["long_score"], 5)
        self.assertLess(a["short_score"], 5)

    def test_extreme_negative_funding_adds_long_point(self):
        c4 = flat_candles(250)
        c1 = flat_candles(250)
        a_neutral = analyze_coin("TEST", c4, c1, hl_ctx(funding_h=0.0))
        a_neg = analyze_coin("TEST", c4, c1, hl_ctx(funding_h=-0.0005))
        self.assertEqual(a_neg["long_score"], a_neutral["long_score"] + 1)
        self.assertEqual(a_neg["short_score"], a_neutral["short_score"])

    def test_non_extreme_funding_changes_nothing(self):
        # Regression: an earlier version awarded +1 to BOTH sides on
        # neutral funding, inflating every score. Non-extreme funding
        # (below the contrarian thresholds) must change nothing.
        c4 = flat_candles(250)
        c1 = flat_candles(250)
        a_zero = analyze_coin("TEST", c4, c1, hl_ctx(funding_h=0.0))
        a_small = analyze_coin("TEST", c4, c1, hl_ctx(funding_h=0.00005))
        self.assertEqual(a_small["long_score"], a_zero["long_score"])
        self.assertEqual(a_small["short_score"], a_zero["short_score"])


def _long_analysis(price=120.0, atr=2.0):
    """Hand-built analysis dict for a strong LONG setup."""
    return {
        "symbol": "TEST", "price": price, "ema20_4h": price - 1.0,
        "ema50_4h": price - 3.0, "ema200_4h": price - 5.0,
        "ema50_1h": price - 1.0, "rsi4": 55.0, "rsi1": 55.0,
        "macd": (0.5, 0.4, 0.1), "atr4": atr, "vol_ratio": 1.5,
        "res_near": price + 5.0, "sup_near": price - 5.0,
        "res_50": price + 10.0, "sup_50": price - 10.0,
        "chg24_pct": 2.0, "dd_from_500h_hi_pct": -3.0,
        "funding_h": 0.0, "long_score": 6, "short_score": 1,
        "n4": 250, "n1": 250,
    }


class TestBuildSignal(unittest.TestCase):
    def test_long_signal_levels_ordered(self):
        sig = build_signal(_long_analysis(), None, hl_ctx(), {})
        self.assertEqual(sig["direction"], "LONG")
        self.assertEqual(sig["confidence"], "HIGH")
        self.assertLess(sig["sl"], sig["entry_lo"])
        self.assertLessEqual(sig["entry_lo"], sig["entry_hi"])
        self.assertLess(sig["entry_hi"], sig["tp1"])
        self.assertLess(sig["tp1"], sig["tp2"])
        # Risk = 1.5 ATR; TP1 = entry mid + 2R, TP2 = +3R.
        mid = (sig["entry_lo"] + sig["entry_hi"]) / 2
        self.assertAlmostEqual(sig["tp1"] - mid, 2 * sig["risk_atr"], places=4)
        self.assertAlmostEqual(sig["tp2"] - mid, 3 * sig["risk_atr"], places=4)

    def test_short_signal_levels_ordered(self):
        a = _long_analysis()
        a["long_score"], a["short_score"] = 1, 6
        sig = build_signal(a, None, hl_ctx(), {})
        self.assertEqual(sig["direction"], "SHORT")
        self.assertGreater(sig["sl"], sig["entry_hi"])
        self.assertGreater(sig["entry_lo"], sig["tp1"])
        self.assertGreater(sig["tp1"], sig["tp2"])

    def test_gate_blocks_weak_long(self):
        a = _long_analysis()
        a["long_score"] = 5  # MEDIUM, below the strong-setup bar of 6
        sig = build_signal(a, "block_long", hl_ctx(), {})
        self.assertEqual(sig["direction"], "WAIT")
        self.assertIn("GATE", sig["reason"])

    def test_gate_passes_strong_long_flagged(self):
        sig = build_signal(_long_analysis(), "block_long", hl_ctx(), {})
        self.assertEqual(sig["direction"], "LONG")
        self.assertTrue(sig["against_btc_gate"])

    def test_gate_does_not_block_opposite_direction(self):
        a = _long_analysis()
        a["long_score"], a["short_score"] = 1, 6
        sig = build_signal(a, "block_long", hl_ctx(), {})
        self.assertEqual(sig["direction"], "SHORT")

    def test_wait_when_no_dominant_direction(self):
        a = _long_analysis()
        a["long_score"], a["short_score"] = 3, 3
        sig = build_signal(a, None, hl_ctx(), {})
        self.assertEqual(sig["direction"], "WAIT")
        self.assertIsNone(sig["confidence"])

    def test_score_four_is_low_signal(self):
        a = _long_analysis()
        a["long_score"] = 4
        sig = build_signal(a, None, hl_ctx(), {})
        self.assertEqual(sig["direction"], "LONG")
        self.assertEqual(sig["confidence"], "LOW")

    def test_extended_price_is_wait(self):
        # Price 10 ATR above EMA20: do not chase.
        a = _long_analysis(price=120.0, atr=2.0)
        a["ema20_4h"] = 100.0
        sig = build_signal(a, None, hl_ctx(), {})
        self.assertEqual(sig["direction"], "WAIT")
        self.assertIn("extended", sig["reason"])

    def test_missing_atr_is_wait(self):
        a = _long_analysis()
        a["atr4"] = None
        sig = build_signal(a, None, hl_ctx(), {})
        self.assertEqual(sig["direction"], "WAIT")
        self.assertIn("ATR", sig["reason"])

    def test_min_score_threshold(self):
        a = _long_analysis()
        a["long_score"] = 5
        sig = build_signal(a, None, hl_ctx(), {}, min_score=6)
        self.assertEqual(sig["direction"], "LONG")  # 5 == min_score-1 -> LOW
        self.assertEqual(sig["confidence"], "LOW")
        a["long_score"] = 4
        sig = build_signal(a, None, hl_ctx(), {}, min_score=6)
        self.assertEqual(sig["direction"], "WAIT")


class TestRegime(unittest.TestCase):
    def _btc(self, long_s, short_s, above_ema=True, funding_h=0.0, dd=-3.0):
        a = _long_analysis()
        a["long_score"], a["short_score"] = long_s, short_s
        a["ema50_4h"] = a["price"] - 3.0 if above_ema else a["price"] + 3.0
        a["funding_h"] = funding_h
        a["dd_from_500h_hi_pct"] = dd
        return a

    def test_bullish_regime(self):
        btc = self._btc(6, 0)
        others = [self._btc(6, 0) for _ in range(4)]
        r = btc_regime(btc, [btc] + others, {"TEST": hl_ctx()})
        self.assertEqual(r["zone"], "BULLISH")
        self.assertGreaterEqual(r["score"], 65)

    def test_bearish_regime(self):
        btc = self._btc(0, 6, above_ema=False, funding_h=0.0005, dd=-25.0)
        others = [self._btc(0, 6, above_ema=False, funding_h=0.0005, dd=-25.0)
                  for _ in range(4)]
        r = btc_regime(btc, [btc] + others, {"TEST": hl_ctx(funding_h=0.0005)})
        self.assertEqual(r["zone"], "BEARISH")
        self.assertLess(r["score"], 40)

    def test_neutral_regime_mixed(self):
        btc = self._btc(3, 3, funding_h=0.0005, dd=-15.0)
        above = self._btc(3, 3, above_ema=True, funding_h=0.0005, dd=-15.0)
        below = self._btc(3, 3, above_ema=False, funding_h=0.0005, dd=-15.0)
        r = btc_regime(btc, [btc, above, below, above, below],
                       {"TEST": hl_ctx(funding_h=0.0005)})
        self.assertEqual(r["zone"], "NEUTRAL")


class TestWatchlistAndGainers(unittest.TestCase):
    def test_long_watchlist_includes_leaning_wait(self):
        a = _long_analysis()
        a["long_score"], a["short_score"] = 3, 1
        sig = build_signal(a, None, hl_ctx(), {})
        self.assertEqual(sig["direction"], "WAIT")
        watch = long_watchlist([sig])
        self.assertEqual(len(watch), 1)
        self.assertEqual(watch[0]["symbol"], "TEST")

    def test_long_watchlist_excludes_action_signals(self):
        sig = build_signal(_long_analysis(), None, hl_ctx(), {})
        self.assertEqual(long_watchlist([sig]), [])

    def test_long_watchlist_excludes_flat_wait(self):
        a = _long_analysis()
        a["long_score"], a["short_score"] = 1, 1
        sig = build_signal(a, None, hl_ctx(), {})
        self.assertEqual(long_watchlist([sig]), [])

    def test_top_gainers_filters_and_sorts(self):
        pool = [
            {"symbol": "AAA", "price": 1.0, "chg24": 50.0, "rank": 100,
             "mcap": 100_000_000, "vol24": 10_000_000},
            {"symbol": "BBB", "price": 1.0, "chg24": 8.0, "rank": 200,
             "mcap": 100_000_000, "vol24": 10_000_000},
            {"symbol": "CCC", "price": 1.0, "chg24": 200.0, "rank": 300,
             "mcap": 1_000_000, "vol24": 10_000_000},   # mcap too small
            {"symbol": "DDD", "price": 1.0, "chg24": 4.0, "rank": 400,
             "mcap": 100_000_000, "vol24": 10_000_000},  # chg too small
            {"symbol": "EEE", "price": 1.0, "chg24": 150.0, "rank": 500,
             "mcap": 100_000_000, "vol24": 10_000_000},
        ]
        out = top_gainers(pool, {}, {"AAA", "BBB", "EEE"})
        self.assertEqual([g["symbol"] for g in out], ["EEE", "AAA", "BBB"])
        self.assertTrue(out[0]["extreme"])
        self.assertFalse(out[1]["extreme"])
        self.assertTrue(all(g["binance_listed"] for g in out))


class TestFetchGuards(unittest.TestCase):
    def test_curl_null_body_raises(self):
        """A transient Hyperliquid 'null' body on HTTP 200 must fail loudly
        (so the caller falls back/retries) instead of returning None."""
        import socket
        from unittest.mock import patch

        from crypto_market_scanner.errors import TransientError
        from crypto_market_scanner.fetch import curl_json

        fake = unittest.mock.Mock()
        fake.returncode = 0
        fake.stdout = "null"
        fake.stderr = ""
        addrinfo = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]
        with patch("crypto_market_scanner.secure_fetch.socket.getaddrinfo",
                   return_value=addrinfo), \
             patch("crypto_market_scanner.fetch.subprocess.run",
                   return_value=fake):
            with self.assertRaises(TransientError):
                curl_json("https://api.hyperliquid.xyz/info", {"type": "x"})

    def test_curl_valid_body_passes_through(self):
        import socket
        from unittest.mock import patch

        from crypto_market_scanner.fetch import curl_json

        fake = unittest.mock.Mock()
        fake.returncode = 0
        fake.stdout = '{"ok": true}'
        fake.stderr = ""
        addrinfo = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]
        with patch("crypto_market_scanner.secure_fetch.socket.getaddrinfo",
                   return_value=addrinfo), \
             patch("crypto_market_scanner.fetch.subprocess.run",
                   return_value=fake):
            self.assertEqual(curl_json("https://api.hyperliquid.xyz/info",
                                       {"type": "x"}), {"ok": True})


if __name__ == "__main__":
    unittest.main()
