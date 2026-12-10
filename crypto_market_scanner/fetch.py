"""Public market-data fetchers for crypto-market-scanner.

Sources (all public, no API key):
- CoinGecko ``/coins/markets`` — market-cap ranking.
- CoinGecko ``/exchanges/binance/tickers`` — public Binance spot listing check.
- Hyperliquid ``info`` endpoint — perpetual candles, funding, open
  interest, 24h volume. Hyperliquid candles are the price feed because
  the Binance REST API is geo-blocked from some networks/regions
  (HTTP 451); Hyperliquid prices broadly track Binance.

All fetched content is treated as data: it is parsed as JSON and only
ever read as numbers/strings. Nothing fetched is executed, rendered as
code, or passed to a shell.
"""

import json
import os
import subprocess
import time
import urllib.error
import urllib.request

from crypto_market_scanner.errors import (
    FetchRefused, TransientError, UpstreamError,
)
from crypto_market_scanner.secure_fetch import build_opener, validate_fetch_url
from crypto_market_scanner.universe import EXCLUDE_SYMBOLS, normalize_coin

# Re-exported here so existing imports keep working.
__all__ = ["EXCLUDE_SYMBOLS"]

HL_URL = "https://api.hyperliquid.xyz/info"
CG_URL = "https://api.coingecko.com/api/v3"
USER_AGENT = {"User-Agent": "crypto-market-scanner/1.0"}


def now_ms():
    return int(time.time() * 1000)


def http_json(url, payload=None, timeout=30, retries=3):
    """GET (``payload=None``) or POST JSON.

    Retries ONLY transient failures (network error, timeout, HTTP 429,
    5xx) with backoff — the ``ccxt`` rule: a user/upstream error (other
    4xx) is raised immediately, never retried, and a refused URL
    (``FetchRefused``) fails before any socket is opened.

    Raises ``FetchRefused`` (SSRF gate), ``TransientError`` (retryable,
    retries exhausted) or ``UpstreamError`` (non-retryable 4xx).
    """
    reason = validate_fetch_url(url)
    if reason is not None:
        raise FetchRefused(f"refusing to fetch {url}: {reason}")
    data = json.dumps(payload).encode() if payload is not None else None
    headers = dict(USER_AGENT)
    if payload is not None:
        headers["Content-Type"] = "application/json"
    opener = build_opener()
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with opener.open(req, timeout=timeout) as resp:
                parsed = json.load(resp)
            if parsed is None:
                raise TransientError("empty/null response body")
            return parsed
        except urllib.error.HTTPError as e:
            if e.code == 429:
                last_err = f"HTTP {e.code}"
                time.sleep(20 * (attempt + 1))
                continue
            if 500 <= e.code < 600:
                last_err = f"HTTP {e.code}"
                time.sleep(3 * (attempt + 1))
                continue
            raise UpstreamError(f"HTTP {e.code} from {url}")
        except TransientError:
            raise
        except Exception as e:  # timeout / connection error
            last_err = str(e)
            time.sleep(3 * (attempt + 1))
    raise TransientError(f"http_json failed {url}: {last_err}")


def curl_json(url, payload, timeout=30):
    """POST JSON via curl.

    Used for Hyperliquid: large chunked responses (``metaAndAssetCtxs``,
    ~73 KB) can trigger ``IncompleteRead`` under urllib, while curl
    returns HTTP 200 in ~2s. ``-f`` fails on HTTP errors and
    ``--max-redirs 0`` refuses redirects (same SSRF rules as the
    urllib path); the URL is validated before any network access.
    """
    reason = validate_fetch_url(url)
    if reason is not None:
        raise FetchRefused(f"refusing to fetch {url}: {reason}")
    data = json.dumps(payload)
    result = subprocess.run(
        ["curl", "-s", "-f", "--max-redirs", "0", "--max-time", str(timeout),
         "-X", "POST", url,
         "-H", "Content-Type: application/json", "-d", data],
        capture_output=True, text=True, timeout=timeout + 10)
    if result.returncode != 0:
        raise TransientError(
            f"curl failed rc={result.returncode}: {result.stderr[:200]}")
    parsed = json.loads(result.stdout)
    if parsed is None:
        # Hyperliquid occasionally answers a transient "null" body on
        # HTTP 200; treat it as a failure so the caller retries/falls back
        # instead of unpacking None downstream.
        raise TransientError("curl returned null body")
    return parsed


def hl_post(payload):
    try:
        return curl_json(HL_URL, payload)
    except TransientError as e:
        # Fallback to urllib (works for small responses). Only transient
        # curl failures fall back — a FetchRefused is a local decision
        # and must not be retried through another client.
        print(f"  [hl_post] curl failed ({e}), falling back to urllib...", flush=True)
        return http_json(HL_URL, payload=payload)


def cg_get(path):
    return http_json(CG_URL + path)


def test_binance_reachability():
    """One probe per run: evidence whether Binance REST is reachable.

    Returns ``{"spot_ping": ..., "fapi_ping": ...}`` with a short status
    string per endpoint. A geo-block (HTTP 451) is a normal, expected
    outcome from some networks — it is recorded, not treated as fatal.
    """
    out = {}
    opener = build_opener()
    for name, url in [
        ("spot_ping", "https://api.binance.com/api/v3/ping"),
        ("fapi_ping", "https://fapi.binance.com/fapi/v1/ping"),
    ]:
        reason = validate_fetch_url(url)
        if reason is not None:
            out[name] = f"REFUSED {reason}"
            continue
        try:
            req = urllib.request.Request(url, headers=dict(USER_AGENT))
            with opener.open(req, timeout=15) as resp:
                out[name] = f"HTTP {resp.status} reachable"
        except urllib.error.HTTPError as e:
            # Collapse to one line: error bodies are multi-line JSON and
            # would break the one-line status in the report.
            body = " ".join(e.read().decode(errors="replace").split())
            out[name] = f"HTTP {e.code} {body}"[:200]
        except Exception as e:
            out[name] = f"ERROR {e}"
    return out


def fetch_cg_top(n=250):
    """Top-N coins by market cap (CoinGecko ``/coins/markets``).

    Records are normalised by ``universe.normalize_coin`` — the single
    canonical coin shape, shared with ``fetch_cg_pages``.
    """
    per_page = 100
    pages = (n + per_page - 1) // per_page
    out = []
    for page in range(1, pages + 1):
        data = cg_get("/coins/markets?vs_currency=usd&order=market_cap_desc"
                      f"&per_page={per_page}&page={page}&sparkline=false"
                      "&price_change_percentage=24h")
        for c in data:
            out.append(normalize_coin(c))
        if page < pages:
            time.sleep(2)
    return out[:n]


def fetch_cg_pages(pages):
    """Specific CoinGecko ``/coins/markets`` pages (gainer pool, rank 201+)."""
    out = []
    for page in pages:
        data = cg_get("/coins/markets?vs_currency=usd&order=market_cap_desc"
                      f"&per_page=100&page={page}&sparkline=false"
                      "&price_change_percentage=24h")
        for c in data:
            out.append(normalize_coin(c))
        time.sleep(2)
    return out


def fetch_binance_spot_bases(max_pages=12):
    """Set of base symbols with a USDT pair on Binance spot (public check)."""
    bases = set()
    for page in range(1, max_pages + 1):
        data = cg_get(f"/exchanges/binance/tickers?per_page=100&page={page}")
        tickers = data.get("tickers", [])
        if not tickers:
            break
        for t in tickers:
            if t.get("target") == "USDT" and t.get("base"):
                bases.add(t["base"].upper())
        if page < max_pages:
            time.sleep(7)  # CoinGecko free tier: go slow
    return bases


def fetch_hl_ctx():
    """Hyperliquid per-asset context: funding/hour, OI, volume, mark price."""
    meta, ctxs = hl_post({"type": "metaAndAssetCtxs"})
    out = {}
    for m, c in zip(meta["universe"], ctxs):
        out[m["name"]] = {
            "funding_h": float(c["funding"]),        # per hour, decimal
            "oi": float(c["openInterest"]),           # coin units
            "day_ntl_vlm": float(c["dayNtlVlm"]),     # USD, 24h
            "mark": float(c["markPx"]),
            "prev_day_px": float(c["prevDayPx"]),
            "max_lev": m.get("maxLeverage"),
        }
    return out


def fetch_candles(coin, interval, hours):
    """Hyperliquid candle snapshot, oldest-first, normalized dicts."""
    end = now_ms()
    start = end - int(hours * 3600 * 1000)
    raw = hl_post({"type": "candleSnapshot", "req": {
        "coin": coin, "interval": interval,
        "startTime": start, "endTime": end}})
    out = []
    for r in raw:
        out.append({"t": int(r["t"]), "o": float(r["o"]), "h": float(r["h"]),
                    "l": float(r["l"]), "c": float(r["c"]), "v": float(r["v"])})
    out.sort(key=lambda x: x["t"])
    return out


def load_oi_snapshot(path):
    if os.path.exists(path):
        try:
            return json.load(open(path))
        except Exception:
            return {}
    return {}


def save_oi_snapshot(path, data):
    json.dump(data, open(path, "w"), indent=1)
