"""CLI entry point for crypto-market-scanner.

Usage:
    python -m crypto_market_scanner [--universe N] [--out DIR]
                                    [--no-gainers] [--min-score N]

Scans the top-N coins by market cap (CoinGecko), keeps the ones listed
on Binance spot, analyses 4H/1H candles from Hyperliquid, and writes a
Markdown report + a JSON file into ``--out`` (default: ``./output``).

Analysis only. This tool NEVER places orders, never holds keys, and
never needs an account.
"""

import argparse
import os
import sys
import time
from datetime import datetime, timezone

from . import __version__
from .analyze import (analyze_coin, btc_regime, build_signal,
                      long_watchlist, top_gainers)
from .fetch import (EXCLUDE_SYMBOLS, fetch_binance_spot_bases,
                    fetch_candles, fetch_cg_pages, fetch_cg_top,
                    fetch_hl_ctx, load_oi_snapshot, save_oi_snapshot,
                    test_binance_reachability)
from .indicators import fmt
from .report import build_json, build_markdown


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="crypto-market-scanner",
        description="Scan top crypto coins for LONG/SHORT entry signals "
                    "(analysis only — never places orders).")
    p.add_argument("--universe", type=int, default=250,
                   help="top-N coins by market cap to scan (default 250)")
    p.add_argument("--out", default="output",
                   help="output directory for report + JSON (default ./output)")
    p.add_argument("--no-gainers", action="store_true",
                   help="skip the top-1000 gainer pool")
    p.add_argument("--min-score", type=int, default=5,
                   help="minimum direction score for an action signal "
                        "(default 5; score 4 still yields a LOW signal)")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p.parse_args(argv)


def run(args):
    t0 = time.time()
    now = datetime.now(timezone.utc)
    date_str = now.strftime("%Y-%m-%d")
    print(f"[{now.strftime('%H:%M:%S')} UTC] crypto-market-scanner v{__version__} "
          f"— start (universe top-{args.universe})")

    print("1) Testing Binance reachability...")
    reach = test_binance_reachability()
    for k, v in reach.items():
        print(f"   {k}: {v}")

    print(f"2) CoinGecko top-{args.universe} by market cap...")
    top = fetch_cg_top(args.universe)
    print(f"   {len(top)} coins")

    print("3) Verifying Binance spot listing (CoinGecko tickers)...")
    bases = fetch_binance_spot_bases()
    print(f"   {len(bases)} USDT base symbols on Binance spot")

    print("4) Hyperliquid metaAndAssetCtxs (funding/OI/volume)...")
    hl_ctx = fetch_hl_ctx()
    print(f"   {len(hl_ctx)} Hyperliquid perps")

    gainers_pool = list(top)
    if not args.no_gainers:
        print("4b) CoinGecko top-1000 for the gainer pool...")
        pool_extra = fetch_cg_pages(range(3, 11))  # ranks 201-1000
        seen = {c["symbol"] for c in top}
        gainers_pool += [c for c in pool_extra if c["symbol"] not in seen]
        print(f"   gainer pool: {len(gainers_pool)} coins (ranks 1-1000)")

    # Universe: top-N ∩ Binance spot, minus stable/wrapped.
    universe, skipped = [], []
    for c in top:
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
    print(f"   effective universe: {len(universe)} coins "
          f"(top-{args.universe} ∩ Binance spot, ex stable/wrapped)")

    os.makedirs(args.out, exist_ok=True)
    oi_path = os.path.join(args.out, "oi_snapshot.json")
    oi_prev = load_oi_snapshot(oi_path)

    analyses, no_candles = [], []
    for c in universe:
        sym = c["symbol"]
        if not c["hl_listed"]:
            no_candles.append((sym, "no Hyperliquid perp — TA candles unavailable"))
            continue
        try:
            c4 = fetch_candles(sym, "4h", 1000)
            time.sleep(0.15)
            c1 = fetch_candles(sym, "1h", 500)
            time.sleep(0.15)
        except Exception as e:
            no_candles.append((sym, f"candle fetch failed: {e}"))
            continue
        if len(c4) < 60 or len(c1) < 60:
            no_candles.append((sym, f"too few candles: 4H={len(c4)} 1H={len(c1)}"))
            continue
        a = analyze_coin(sym, c4, c1, hl_ctx.get(sym, {}))
        a["rank"] = c["rank"]
        a["mcap"] = c["mcap"]
        analyses.append(a)
        print(f"   {sym}: 4H bars={len(c4)} L={a['long_score']} "
              f"S={a['short_score']} RSI4={a['rsi4']:.0f} px={fmt(a['price'])}")
    print(f"   analysed: {len(analyses)} coins; no candles: {len(no_candles)}")

    # BTC regime + gate.
    btc_a = next((a for a in analyses if a["symbol"] == "BTC"), None)
    regime = gate = None
    if btc_a:
        regime = btc_regime(btc_a, analyses, hl_ctx)
        if btc_a["short_score"] >= 5:
            gate = "block_long"
        elif btc_a["long_score"] >= 6:
            gate = "block_short"
        print(f"   BTC regime (proxy): {regime['zone']} score "
              f"{regime['score']}/100; gate={gate}")
    else:
        print("   BTC not in analyses — regime UNKNOWN, gate inactive")

    signals = []
    for a in analyses:
        sig = build_signal(a, gate if a["symbol"] != "BTC" else None,
                           hl_ctx.get(a["symbol"], {}), oi_prev,
                           min_score=args.min_score)
        sig["rank"] = a["rank"]
        sig["mcap"] = a["mcap"]
        signals.append(sig)
    longs = [s for s in signals if s["direction"] == "LONG"]
    shorts = [s for s in signals if s["direction"] == "SHORT"]
    waits = [s for s in signals if s["direction"] == "WAIT"]

    watch = long_watchlist(signals)
    ana_by_sym = {a["symbol"]: a for a in analyses}
    gainers = [] if args.no_gainers else top_gainers(
        gainers_pool, ana_by_sym, bases)

    # Save OI snapshot for the next run.
    save_oi_snapshot(oi_path, {
        sym: ctx["oi"] for sym, ctx in hl_ctx.items()
        if sym in {a["symbol"] for a in analyses}} | {"_ts": now.isoformat()})

    data = {
        "generated_utc": now.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "generated_local": now.strftime("%Y-%m-%d %H:%M UTC"),
        "scanner_version": __version__,
        "binance_reachability": reach,
        "universe_top": len(top),
        "universe_n": args.universe,
        "universe_effective": len(universe),
        "analyzed": len(analyses),
        "regime": regime,
        "btc_gate": gate,
        "counts": {"LONG": len(longs), "SHORT": len(shorts), "WAIT": len(waits),
                   "LONG_WATCH": len(watch), "TOP_GAINERS": len(gainers)},
        "gainers_disabled": args.no_gainers,
        "signals": signals,
        "long_watch": watch,
        "top_gainers": gainers,
        "no_candles": no_candles,
        "skipped": skipped,
        "oi_prev": oi_prev,
    }
    md_path = os.path.join(args.out, f"signals-{date_str}.md")
    js_path = os.path.join(args.out, f"signals-{date_str}.json")
    open(md_path, "w").write(build_markdown(data))
    open(js_path, "w").write(build_json(data))

    dt = time.time() - t0
    print(f"\nDONE in {dt:.0f}s — LONG {len(longs)} SHORT {len(shorts)} "
          f"WAIT {len(waits)} WATCH {len(watch)} GAINERS {len(gainers)}")
    print(f"  MD:   {md_path}\n  JSON: {js_path}")
    return data


def main(argv=None):
    args = parse_args(argv)
    if args.min_score < 1 or args.min_score > 7:
        print("error: --min-score must be 1-7", file=sys.stderr)
        return 2
    run(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
