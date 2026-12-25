"""Offline tests for upstream payload contracts + coverage (v0.6.0)."""

import unittest

from crypto_market_scanner.contract import (
    ContractError, coverage_summary, parse_hl_ctx, validate_candles,
)

H4 = 14_400_000
BASE = 1_700_006_400_000  # aligned to 4h buckets


def bar(i, o=100.0, h=110.0, l=90.0, c=105.0, v=10.0, t=None):
    return {"t": BASE + i * H4 if t is None else t,
            "o": str(o), "h": str(h), "l": str(l), "c": str(c),
            "v": str(v), "T": 0, "n": 1, "s": "BTC", "i": "4h"}


def series(n=5):
    return [bar(i) for i in range(n)]


class CandleContractTest(unittest.TestCase):
    def test_clean_series_no_warnings(self):
        candles, warnings = validate_candles(
            series(), "4h", now_ms=BASE + 4 * H4 + 1000)
        self.assertEqual(len(candles), 5)
        self.assertEqual(warnings, [])
        self.assertEqual(candles[0]["c"], 105.0)  # strings -> floats

    def test_empty_payload_warns_not_raises(self):
        candles, warnings = validate_candles([], "4h")
        self.assertEqual(candles, [])
        self.assertIn("empty", warnings[0])

    def test_non_list_payload_rejected(self):
        for bad in ({"t": 1}, "candles", None, 42):
            with self.assertRaises(ContractError):
                validate_candles(bad, "4h")

    def test_unknown_interval_rejected(self):
        with self.assertRaises(ContractError):
            validate_candles(series(), "15m")

    def test_missing_key_named(self):
        rows = series()
        del rows[2]["v"]
        with self.assertRaisesRegex(ContractError, "missing keys: v"):
            validate_candles(rows, "4h")

    def test_bool_and_nonfinite_are_not_prices(self):
        for bad in (True, None, "nan", "inf", [1], "abc"):
            rows = series()
            rows[1]["c"] = bad
            with self.assertRaises(ContractError, msg=repr(bad)):
                validate_candles(rows, "4h")

    def test_nonpositive_price_and_negative_volume_rejected(self):
        rows = series(); rows[0]["o"] = "0"
        with self.assertRaises(ContractError):
            validate_candles(rows, "4h")
        rows = series(); rows[0]["v"] = "-1"
        with self.assertRaises(ContractError):
            validate_candles(rows, "4h")

    def test_self_contradicting_ohlc_rejected(self):
        rows = series(); rows[3]["h"] = "104"  # below close 105
        with self.assertRaisesRegex(ContractError, "high .* below"):
            validate_candles(rows, "4h")
        rows = series(); rows[3]["l"] = "101"  # above open 100
        with self.assertRaisesRegex(ContractError, "low .* above"):
            validate_candles(rows, "4h")

    def test_duplicate_timestamp_rejected(self):
        rows = series() + [bar(2)]
        with self.assertRaisesRegex(ContractError, "duplicate"):
            validate_candles(rows, "4h")

    def test_fractional_or_nonpositive_timestamp_rejected(self):
        for bad_t in (BASE + 0.5, 0, -H4, "soon"):
            rows = series(); rows[0]["t"] = bad_t
            with self.assertRaises(ContractError, msg=repr(bad_t)):
                validate_candles(rows, "4h")

    def test_out_of_order_sorted_but_warned(self):
        rows = series()
        rows[1], rows[3] = rows[3], rows[1]
        candles, warnings = validate_candles(rows, "4h")
        self.assertEqual([c["t"] for c in candles],
                         sorted(c["t"] for c in candles))
        self.assertTrue(any("out of order" in w for w in warnings))

    def test_gap_counts_missing_bars(self):
        rows = [bar(0), bar(1), bar(4)]  # bars 2,3 missing
        _, warnings = validate_candles(rows, "4h")
        self.assertTrue(any("2 missing 4h bar(s)" in w for w in warnings))

    def test_irregular_spacing_and_misalignment_warned(self):
        rows = [bar(0), bar(1, t=BASE + H4 + 1000)]
        _, warnings = validate_candles(rows, "4h")
        self.assertTrue(any("irregularly spaced" in w for w in warnings))
        self.assertTrue(any("not aligned" in w for w in warnings))

    def test_future_bar_rejected_stale_series_warned(self):
        with self.assertRaisesRegex(ContractError, "future"):
            validate_candles(series(), "4h", now_ms=BASE)
        _, warnings = validate_candles(
            series(), "4h", now_ms=BASE + 4 * H4 + 3 * H4)
        self.assertTrue(any("stale series" in w for w in warnings))

    def test_no_now_means_no_stale_check(self):
        _, warnings = validate_candles(series(), "4h")
        self.assertEqual(warnings, [])


def ctx_payload(n=2):
    meta = {"universe": [{"name": f"C{i}", "maxLeverage": 10}
                         for i in range(n)]}
    ctxs = [{"funding": "0.0001", "openInterest": "100",
             "dayNtlVlm": "1000000", "markPx": "50",
             "prevDayPx": "49"} for _ in range(n)]
    return [meta, ctxs]


class HlCtxContractTest(unittest.TestCase):
    def test_clean_payload_parsed(self):
        out = parse_hl_ctx(ctx_payload())
        self.assertEqual(sorted(out), ["C0", "C1"])
        self.assertEqual(out["C0"]["mark"], 50.0)
        self.assertEqual(out["C0"]["max_lev"], 10)

    def test_length_mismatch_not_zip_truncated(self):
        payload = ctx_payload(3)
        payload[1] = payload[1][:2]
        with self.assertRaisesRegex(ContractError, "length mismatch"):
            parse_hl_ctx(payload)

    def test_shape_violations_rejected(self):
        for bad in (None, {}, [{}], [{"universe": []}],
                    [{"universe": {}}, []], [{"universe": []}, {}]):
            with self.assertRaises(ContractError, msg=repr(bad)):
                parse_hl_ctx(bad)

    def test_duplicate_name_and_missing_field_rejected(self):
        payload = ctx_payload()
        payload[0]["universe"][1]["name"] = "C0"
        with self.assertRaisesRegex(ContractError, "duplicate"):
            parse_hl_ctx(payload)
        payload = ctx_payload()
        del payload[1][0]["funding"]
        with self.assertRaisesRegex(ContractError, "missing keys: funding"):
            parse_hl_ctx(payload)

    def test_bad_numbers_rejected(self):
        for field, value in (("markPx", "0"), ("prevDayPx", "-1"),
                             ("openInterest", "-5"),
                             ("dayNtlVlm", "nan"), ("funding", True)):
            payload = ctx_payload()
            payload[1][0][field] = value
            with self.assertRaises(ContractError, msg=field):
                parse_hl_ctx(payload)


class CoverageTest(unittest.TestCase):
    def test_complete_degraded_poor_empty(self):
        self.assertEqual(
            coverage_summary(200, 100, 100, 0)["verdict"], "complete")
        # Degraded series caps the verdict even at 100% coverage.
        self.assertEqual(
            coverage_summary(200, 100, 100, 3)["verdict"], "degraded")
        self.assertEqual(
            coverage_summary(200, 100, 85, 0)["verdict"], "degraded")
        self.assertEqual(
            coverage_summary(200, 100, 50, 0)["verdict"], "poor")
        empty = coverage_summary(200, 0, 0, 0)
        self.assertEqual(empty["verdict"], "empty")
        self.assertIsNone(empty["coverage_pct_of_scannable"])

    def test_counts_and_pct(self):
        cov = coverage_summary(200, 120, 90, 2)
        self.assertEqual(cov["coverage_pct_of_scannable"], 75.0)
        self.assertEqual(cov["not_analyzed"], 110)
        self.assertEqual(cov["degraded_series"], 2)

    def test_impossible_counts_rejected(self):
        for args in ((100, 120, 0, 0), (100, 50, 60, 0),
                     (100, 50, 40, 41), (-1, 0, 0, 0),
                     (100, 50, 40.0, 0), (100, 50, True, 0)):
            with self.assertRaises(ValueError, msg=repr(args)):
                coverage_summary(*args)


if __name__ == "__main__":
    unittest.main()
