"""Offline unit tests for v0.3.0: typed errors + canonical universe.

Patterns applied from ``ccxt`` (MIT): a typed error hierarchy where
only transient failures are retried, and a market catalog loaded once
(``load_markets``) that every consumer validates against.

All tests are offline: network and DNS are mocked.
Run:  python -m unittest discover -s tests -v
"""

import io
import socket
import unittest
import urllib.error
from unittest.mock import Mock, patch

from crypto_market_scanner.errors import (
    FetchRefused, ScannerError, TransientError, UpstreamError,
)
from crypto_market_scanner.fetch import curl_json, http_json
from crypto_market_scanner.universe import COIN_KEYS, Universe, normalize_coin


def _addrinfo(ip):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))]


def _http_error(url, code):
    return urllib.error.HTTPError(url, code, "error", {}, None)


def _ok_response(body='{"ok": true}'):
    """Fake urllib response object: a context manager json.load can read."""
    resp = Mock()
    resp.__enter__ = Mock(return_value=io.StringIO(body))
    resp.__exit__ = Mock(return_value=False)
    return resp


class TestErrorHierarchy(unittest.TestCase):
    def test_all_errors_are_scanner_errors(self):
        for cls in (FetchRefused, TransientError, UpstreamError):
            self.assertTrue(issubclass(cls, ScannerError))
            self.assertTrue(issubclass(cls, Exception))

    def test_fetch_refused_is_not_transient(self):
        self.assertFalse(issubclass(FetchRefused, TransientError))


def _mock_opener(*side_effects):
    opener = Mock()
    opener.open = Mock(side_effect=list(side_effects))
    return opener


class TestHttpJsonRetry(unittest.TestCase):
    URL = "https://api.coingecko.com/api/v3/ping"

    def _run(self, opener):
        with patch("crypto_market_scanner.secure_fetch.socket.getaddrinfo",
                   return_value=_addrinfo("8.8.8.8")), \
             patch("crypto_market_scanner.fetch.build_opener",
                   return_value=opener), \
             patch("crypto_market_scanner.fetch.time.sleep"):
            return http_json(self.URL)

    def test_429_retried_then_succeeds(self):
        opener = _mock_opener(_http_error(self.URL, 429), _ok_response())
        self.assertEqual(self._run(opener), {"ok": True})
        self.assertEqual(opener.open.call_count, 2)

    def test_500_retried_then_succeeds(self):
        opener = _mock_opener(_http_error(self.URL, 500), _ok_response())
        self.assertEqual(self._run(opener), {"ok": True})
        self.assertEqual(opener.open.call_count, 2)

    def test_400_raises_upstream_without_retry(self):
        opener = _mock_opener(_http_error(self.URL, 400))
        with self.assertRaises(UpstreamError):
            self._run(opener)
        self.assertEqual(opener.open.call_count, 1)

    def test_404_raises_upstream_without_retry(self):
        opener = _mock_opener(_http_error(self.URL, 404))
        with self.assertRaises(UpstreamError):
            self._run(opener)
        self.assertEqual(opener.open.call_count, 1)

    def test_network_error_retried_then_exhausted(self):
        opener = _mock_opener(
            urllib.error.URLError("boom"),
            urllib.error.URLError("boom"),
            urllib.error.URLError("boom"))
        with self.assertRaises(TransientError):
            self._run(opener)
        self.assertEqual(opener.open.call_count, 3)

    def test_null_body_is_transient_not_retried_as_success(self):
        opener = _mock_opener(_ok_response("null"))
        with self.assertRaises(TransientError):
            self._run(opener)
        self.assertEqual(opener.open.call_count, 1)


class TestCurlJsonErrors(unittest.TestCase):
    URL = "https://api.hyperliquid.xyz/info"

    def _run(self, fake):
        with patch("crypto_market_scanner.secure_fetch.socket.getaddrinfo",
                   return_value=_addrinfo("8.8.8.8")), \
             patch("crypto_market_scanner.fetch.subprocess.run",
                   return_value=fake):
            return curl_json(self.URL, {"type": "x"})

    def test_nonzero_rc_is_transient(self):
        fake = Mock(returncode=22, stdout="", stderr="HTTP 404")
        with self.assertRaises(TransientError):
            self._run(fake)

    def test_null_body_is_transient(self):
        fake = Mock(returncode=0, stdout="null", stderr="")
        with self.assertRaises(TransientError):
            self._run(fake)


class TestRefusalContract(unittest.TestCase):
    """Contract test: BOTH fetch paths refuse the same bad URLs,
    before any network or subprocess is touched (ccxt-style contract
    test — one behaviour, every adapter)."""

    BAD_URLS = [
        "https://evil.example.com/x",
        "http://api.coingecko.com/x",
        "https://user:pass@api.coingecko.com/x",
        "https://127.0.0.1:8899/x",
    ]

    def test_http_and_curl_refuse_the_same_urls(self):
        for url in self.BAD_URLS:
            with patch("urllib.request.OpenerDirector.open",
                       side_effect=AssertionError("network touched")), \
                 patch("crypto_market_scanner.fetch.subprocess.run",
                       side_effect=AssertionError("subprocess touched")):
                with self.assertRaises(FetchRefused, msg=f"http_json {url}"):
                    http_json(url)
                with self.assertRaises(FetchRefused, msg=f"curl_json {url}"):
                    curl_json(url, {"type": "x"})


def _raw_coin(**overrides):
    raw = {"id": "bitcoin", "symbol": "btc", "name": "Bitcoin",
           "market_cap_rank": 1, "market_cap": 1_000_000,
           "current_price": 50000.0, "total_volume": 12345.0,
           "price_change_percentage_24h": 1.5}
    raw.update(overrides)
    return raw


class TestNormalizeCoin(unittest.TestCase):
    def test_canonical_keys_in_fixed_order(self):
        rec = normalize_coin(_raw_coin())
        self.assertEqual(list(rec.keys()), list(COIN_KEYS))
        self.assertEqual(rec["symbol"], "BTC")
        self.assertEqual(rec["rank"], 1)
        self.assertEqual(rec["chg24"], 1.5)

    def test_missing_optional_fields_become_none(self):
        rec = normalize_coin({"id": "x", "symbol": "x"})
        self.assertIsNone(rec["name"])
        self.assertIsNone(rec["mcap"])
        self.assertIsNone(rec["price"])

    def test_missing_id_or_symbol_rejected(self):
        with self.assertRaises(ValueError):
            normalize_coin(_raw_coin(id=None))
        with self.assertRaises(ValueError):
            normalize_coin(_raw_coin(symbol=""))
        with self.assertRaises(ValueError):
            normalize_coin({"id": "x"})

    def test_non_dict_rejected(self):
        with self.assertRaises(ValueError):
            normalize_coin(["bitcoin"])


class TestUniverse(unittest.TestCase):
    def _catalog(self):
        return Universe([
            normalize_coin(_raw_coin(id="bitcoin", symbol="btc")),
            normalize_coin(_raw_coin(id="ethereum", symbol="eth",
                                     market_cap_rank=2)),
            normalize_coin(_raw_coin(id="tether", symbol="usdt",
                                     market_cap_rank=3)),
            normalize_coin(_raw_coin(id="solana", symbol="sol",
                                     market_cap_rank=4)),
        ])

    def test_top_n(self):
        self.assertEqual([c["symbol"] for c in self._catalog().top(2)],
                         ["BTC", "ETH"])

    def test_by_symbol_lookup(self):
        u = self._catalog()
        self.assertEqual(u.by_symbol["SOL"]["id"], "solana")
        self.assertEqual(len(u), 4)

    def test_duplicate_symbol_first_wins(self):
        u = Universe([
            normalize_coin(_raw_coin(id="bitcoin", symbol="btc")),
            normalize_coin(_raw_coin(id="bitcoin-wrapped", symbol="btc",
                                     market_cap_rank=99)),
        ])
        self.assertEqual(u.by_symbol["BTC"]["id"], "bitcoin")
        self.assertEqual(u.duplicates, 1)

    def test_gainer_pool_deduplicates_by_symbol(self):
        u = self._catalog()
        extra = [normalize_coin(_raw_coin(id="bitcoin", symbol="btc")),
                 normalize_coin(_raw_coin(id="dogecoin", symbol="doge",
                                          market_cap_rank=500))]
        pool = u.gainer_pool(extra)
        syms = [c["symbol"] for c in pool]
        self.assertEqual(syms.count("BTC"), 1)
        self.assertIn("DOGE", syms)
        self.assertEqual(len(pool), 5)

    def test_effective_applies_listing_and_exclusion(self):
        u = self._catalog()
        universe, skipped = u.effective(
            bases={"BTC", "ETH", "SOL"},
            hl_ctx={"BTC": {}, "ETH": {}})
        self.assertEqual([c["symbol"] for c in universe],
                         ["BTC", "ETH", "SOL"])
        self.assertTrue(all(c["binance_listed"] for c in universe))
        self.assertEqual([c["hl_listed"] for c in universe],
                         [True, True, False])
        # USDT excluded as stable; nothing else skipped.
        self.assertEqual(skipped, [
            ("USDT", "stable/wrapped — not a standalone signal"),
        ])

    def test_effective_keeps_coin_without_hl_perp_flagged(self):
        u = self._catalog()
        universe, _ = u.effective(
            bases={"BTC", "ETH", "SOL", "USDT"},
            hl_ctx={"BTC": {}})
        sol = [c for c in universe if c["symbol"] == "SOL"][0]
        self.assertFalse(sol["hl_listed"])
        self.assertTrue(sol["binance_listed"])

    def test_effective_skips_unlisted(self):
        u = self._catalog()
        _, skipped = u.effective(bases={"BTC"}, hl_ctx={})
        reasons = dict(skipped)
        self.assertEqual(reasons["ETH"],
                         "not listed on Binance spot (CoinGecko)")


if __name__ == "__main__":
    unittest.main()
