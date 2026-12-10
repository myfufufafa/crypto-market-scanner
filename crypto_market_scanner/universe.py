"""The market universe: one canonical coin catalog, loaded once.

Pattern learned from ``ccxt`` (MIT): ``load_markets`` loads the
exchange's market catalog *once*, and every later call validates
against that in-memory catalog instead of re-fetching or re-deriving
it. The scanner had the opposite shape: ``fetch_cg_top`` and
``fetch_cg_pages`` each ran their own copy of the CoinGecko
normalisation loop, and the CLI rebuilt the effective universe by hand
from raw dicts — three places that could disagree about what a coin
record looks like.

Now there is exactly one canonical coin record and one place that
builds it:

- ``normalize_coin`` turns one raw CoinGecko ``/coins/markets`` entry
  into the canonical record. Every fetcher uses it, so the top-N list
  and the gainer pool always have the same shape and the same keys.
- ``Universe`` holds the loaded catalog (list + symbol index) and
  answers every question the CLI used to compute inline: ``top(n)``,
  ``gainer_pool(extra)`` (deduplicated by symbol), and
  ``effective(bases, hl_ctx)`` (Binance listing + stable/wrapped
  exclusion + Hyperliquid availability, with the skip reasons).

The catalog is data, not a network client: fetching still lives in
``fetch.py``. A ``Universe`` can be built from fixture data in tests
without touching the network.
"""

from __future__ import annotations

# Stablecoins, wrapped assets and staking proxies: never scanned as
# standalone trade signals.
EXCLUDE_SYMBOLS = {
    "USDT", "USDC", "DAI", "FDUSD", "USDE", "TUSD", "USD1", "USDD", "PYUSD",
    "STETH", "WSTETH", "WBTC", "WBETH", "WEETH", "CBBTC", "WETH", "RETH",
    "SUSDE", "EUTBL", "XAUT", "PAXG",
}

# The canonical coin record: exactly these keys, in this order, for
# every coin from every source. Consumers (analysis, gainers, report)
# can rely on the shape instead of re-checking it.
COIN_KEYS = ("id", "symbol", "name", "rank", "mcap", "price", "vol24",
             "chg24")


def normalize_coin(raw):
    """One raw CoinGecko ``/coins/markets`` entry -> canonical record.

    ``id`` and ``symbol`` are required (a record without them cannot
    be looked up or matched); the numeric fields may be ``None`` when
    the API omits them. ``symbol`` is uppercased — CoinGecko returns
    lowercase symbols, and every downstream lookup (Binance bases,
    Hyperliquid ctx, analysis) is keyed by uppercase symbol.
    """
    if not isinstance(raw, dict):
        raise ValueError(f"coin record must be a dict, got {type(raw).__name__}")
    coin_id = raw.get("id")
    symbol = raw.get("symbol")
    if not coin_id or not symbol:
        raise ValueError("coin record needs 'id' and 'symbol'")
    return {
        "id": coin_id,
        "symbol": str(symbol).upper(),
        "name": raw.get("name"),
        "rank": raw.get("market_cap_rank"),
        "mcap": raw.get("market_cap"),
        "price": raw.get("current_price"),
        "vol24": raw.get("total_volume"),
        "chg24": raw.get("price_change_percentage_24h"),
    }


class Universe:
    """A loaded coin catalog: the top-N list plus a symbol index.

    Built once per run from the CoinGecko pages, then queried by the
    CLI. Duplicate symbols (same symbol, different CoinGecko id — e.g.
    a wrapped variant) keep the first occurrence, which is the
    higher-ranked one; the duplicate is counted, not silently merged.
    """

    def __init__(self, coins):
        self.coins = list(coins)
        self.by_symbol = {}
        self.duplicates = 0
        for c in self.coins:
            sym = c["symbol"]
            if sym in self.by_symbol:
                self.duplicates += 1
                continue
            self.by_symbol[sym] = c

    def __len__(self):
        return len(self.coins)

    def top(self, n):
        """First ``n`` coins of the catalog, in market-cap order."""
        return self.coins[:n]

    def gainer_pool(self, extra):
        """Top-N catalog plus extra pages, deduplicated by symbol.

        The gainer pool spans ranks 1-1000 while the scan universe is
        only the top-N; the extra pages may repeat symbols already in
        the catalog, so the merge keeps the catalog's copy.
        """
        seen = {c["symbol"] for c in self.coins}
        pool = list(self.coins)
        for c in extra:
            if c["symbol"] not in seen:
                seen.add(c["symbol"])
                pool.append(c)
        return pool

    def effective(self, bases, hl_ctx):
        """The scannable universe: top-N ∩ Binance spot, ex stable/wrapped.

        Returns ``(universe, skipped)`` where each skipped entry is a
        ``(symbol, reason)`` pair. Each coin is annotated in place with
        ``binance_listed`` (always True here) and ``hl_listed`` (whether
        a Hyperliquid perp — and therefore TA candles — exists).
        """
        universe, skipped = [], []
        for c in self.coins:
            sym = c["symbol"]
            if sym in EXCLUDE_SYMBOLS:
                skipped.append((sym, "stable/wrapped — not a standalone signal"))
                continue
            if sym not in bases:
                skipped.append((sym, "not listed on Binance spot (CoinGecko)"))
                continue
            c["binance_listed"] = True
            c["hl_listed"] = sym in hl_ctx
            universe.append(c)
        return universe, skipped
