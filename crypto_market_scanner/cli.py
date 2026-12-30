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
from .contract import coverage_summary
from .history import (HistoryError, analyze_history, load_history)
from .history import render_json as render_history_json
from .history import render_text as render_history_text
from .analyze import (analyze_coin, btc_regime, build_signal,
                      long_watchlist, top_gainers)
from .fetch import (fetch_binance_spot_bases,
                    fetch_candles, fetch_cg_pages, fetch_cg_top,
                    fetch_hl_ctx, load_oi_snapshot, save_oi_snapshot,
                    test_binance_reachability)
from .indicators import fmt
from .report import build_json, build_markdown
from .snapshot import (SnapshotError, canonical, compare,
                       load_snapshot_file, previous_snapshot,
                       render_json, render_markdown, snapshot_filename,
                       write_snapshot)
from .universe import Universe


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="crypto-market-scanner",
        description="Scan top crypto coins for LONG/SHORT entry signals "
                    "(analysis only — never places orders).")
    p.add_argument("--universe", type=int, default=250,
                   help="top-N coins by market cap to scan (default 250)")
    p.add_argument("--out", default="output",
                   help="output directory for report + JSON (default ./output)")
    p.add_argument("--dry-run", action="store_true",
                   help="preview only: run the full scan and print the "
                        "report + the exact files that WOULD be written, "
                        "but write nothing (no report, JSON, snapshot, or "
                        "OI snapshot; the output directory is not created)")
    p.add_argument("--no-gainers", action="store_true",
                   help="skip the top-1000 gainer pool")
    p.add_argument("--min-score", type=int, default=5,
                   help="minimum direction score for an action signal "
                        "(default 5; score 4 still yields a LOW signal)")
    p.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"),
                   help="offline: diff two signals/snapshot JSON files "
                        "and exit (no network)")
    p.add_argument("--compare-format", choices=("markdown", "json"),
                   default="markdown", help="--compare output format")
    p.add_argument("--compare-out", metavar="FILE",
                   help="write --compare output to FILE instead of stdout")
    p.add_argument("--history", metavar="DIR",
                   help="offline: signal-persistence report over the "
                        "retained snapshots in DIR (streaks, flapping, "
                        "persistent actions; no network)")
    p.add_argument("--history-format", choices=("text", "json"),
                   default="text", help="--history output format")
    p.add_argument("--history-out", metavar="FILE",
                   help="write --history output to FILE instead of stdout")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p.parse_args(argv)


def plan_writes(out_dir, now):
    """Every file a scan would write, computed BEFORE any of them is.

    Preview-before-effect: the plan is printed at scan start (and is
    all a --dry-run ever produces), so the operator sees the exact
    side effects up front instead of discovering them afterwards.
    The snapshot name is the base name; an append-only same-second
    rerun may add a -2/-3 suffix at write time.
    """
    date_str = now.strftime("%Y-%m-%d")
    snap_dir = os.path.join(out_dir, "snapshots")
    return {
        "markdown": os.path.join(out_dir, f"signals-{date_str}.md"),
        "json": os.path.join(out_dir, f"signals-{date_str}.json"),
        "oi_snapshot": os.path.join(out_dir, "oi_snapshot.json"),
        "snapshot_dir": snap_dir,
        "snapshot": os.path.join(snap_dir, snapshot_filename(now)),
    }


def persist_run(data, out_dir, now, oi_data, dry_run=False):
    """Write a finished scan's files, or only plan them (dry_run).

    Returns the plan dict; in a real run the "snapshot" entry is the
    actual append-only path written. A dry run touches nothing: no
    directory creation, no report/JSON, no snapshot, no OI update —
    so the next real run still diffs against the same previous
    snapshot and the same OI baseline.
    """
    plan = plan_writes(out_dir, now)
    if dry_run:
        return plan
    os.makedirs(out_dir, exist_ok=True)
    save_oi_snapshot(plan["oi_snapshot"], oi_data)
    with open(plan["markdown"], "w", encoding="utf-8") as fh:
        fh.write(build_markdown(data))
    with open(plan["json"], "w", encoding="utf-8") as fh:
        fh.write(build_json(data))
    plan["snapshot"] = write_snapshot(plan["snapshot_dir"],
                                      canonical(data), now)
    return plan


def run_compare(args):
    """Offline run-to-run diff; never touches the network."""
    try:
        before = load_snapshot_file(args.compare[0])
        after = load_snapshot_file(args.compare[1])
    except SnapshotError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    diff = compare(before, after)
    text = (render_json(diff) if args.compare_format == "json"
            else render_markdown(diff))
    if args.compare_out:
        with open(args.compare_out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        print(f"wrote {args.compare_out}")
    else:
        print(text)
    return 0


def run_history(args):
    """Offline persistence report; never touches the network."""
    try:
        report = analyze_history(load_history(args.history))
    except (HistoryError, SnapshotError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    text = (render_history_json(report)
            if args.history_format == "json"
            else render_history_text(report))
    if args.history_out:
        with open(args.history_out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        print(f"wrote {args.history_out}")
    else:
        print(text)
    return 0


def run(args):
    t0 = time.time()
    now = datetime.now(timezone.utc)
    plan = plan_writes(args.out, now)
    print(f"[{now.strftime('%H:%M:%S')} UTC] crypto-market-scanner v{__version__} "
          f"— start (universe top-{args.universe})")
    if args.dry_run:
        print("   DRY RUN — preview only, nothing will be written. "
              "Files that WOULD be written:")
        for key in ("markdown", "json", "oi_snapshot", "snapshot"):
            print(f"     {plan[key]}")

    print("1) Testing Binance reachability...")
    reach = test_binance_reachability()
    for k, v in reach.items():
        print(f"   {k}: {v}")

    print(f"2) CoinGecko top-{args.universe} by market cap...")
    top = fetch_cg_top(args.universe)
    print(f"   {len(top)} coins")
    catalog = Universe(top)

    print("3) Verifying Binance spot listing (CoinGecko tickers)...")
    bases = fetch_binance_spot_bases()
    print(f"   {len(bases)} USDT base symbols on Binance spot")

    print("4) Hyperliquid metaAndAssetCtxs (funding/OI/volume)...")
    hl_ctx = fetch_hl_ctx()
    print(f"   {len(hl_ctx)} Hyperliquid perps")

    gainers_pool = catalog.coins
    if not args.no_gainers:
        print("4b) CoinGecko top-1000 for the gainer pool...")
        pool_extra = fetch_cg_pages(range(3, 11))  # ranks 201-1000
        gainers_pool = catalog.gainer_pool(pool_extra)
        print(f"   gainer pool: {len(gainers_pool)} coins (ranks 1-1000)")

    # Universe: top-N ∩ Binance spot, minus stable/wrapped (loaded once,
    # validated against the catalog — the ccxt load_markets pattern).
    universe, skipped = catalog.effective(bases, hl_ctx)
    print(f"   effective universe: {len(universe)} coins "
          f"(top-{args.universe} ∩ Binance spot, ex stable/wrapped)")

    if not args.dry_run:
        os.makedirs(args.out, exist_ok=True)
    oi_path = plan["oi_snapshot"]
    oi_prev = load_oi_snapshot(oi_path)

    analyses, no_candles = [], []
    data_warnings = {}
    for c in universe:
        sym = c["symbol"]
        if not c["hl_listed"]:
            no_candles.append((sym, "no Hyperliquid perp — TA candles unavailable"))
            continue
        try:
            c4, warn4 = fetch_candles(sym, "4h", 1000)
            time.sleep(0.15)
            c1, warn1 = fetch_candles(sym, "1h", 500)
            time.sleep(0.15)
        except Exception as e:
            no_candles.append((sym, f"candle fetch failed: {e}"))
            continue
        if len(c4) < 60 or len(c1) < 60:
            no_candles.append((sym, f"too few candles: 4H={len(c4)} 1H={len(c1)}"))
            continue
        warnings = [f"4H: {w}" for w in warn4] + [f"1H: {w}" for w in warn1]
        if warnings:
            data_warnings[sym] = warnings
        a = analyze_coin(sym, c4, c1, hl_ctx.get(sym, {}))
        a["rank"] = c["rank"]
        a["mcap"] = c["mcap"]
        a["data_warnings"] = warnings
        analyses.append(a)
        print(f"   {sym}: 4H bars={len(c4)} L={a['long_score']} "
              f"S={a['short_score']} RSI4={a['rsi4']:.0f} px={fmt(a['price'])}")
    scannable = sum(1 for c in universe if c["hl_listed"])
    coverage = coverage_summary(len(universe), scannable,
                                  len(analyses), len(data_warnings))
    print(f"   analysed: {len(analyses)} coins; no candles: {len(no_candles)}")
    print(f"   data coverage: {coverage['coverage_pct_of_scannable']}% of "
          f"{scannable} scannable, {len(data_warnings)} degraded "
          f"series — verdict {coverage['verdict']}")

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
        sig["data_warnings"] = a.get("data_warnings", [])
        signals.append(sig)
    longs = [s for s in signals if s["direction"] == "LONG"]
    shorts = [s for s in signals if s["direction"] == "SHORT"]
    waits = [s for s in signals if s["direction"] == "WAIT"]

    watch = long_watchlist(signals)
    ana_by_sym = {a["symbol"]: a for a in analyses}
    gainers = [] if args.no_gainers else top_gainers(
        gainers_pool, ana_by_sym, bases)

    # OI snapshot for the next run (written by persist_run; a dry run
    # must not move this baseline).
    oi_data = {sym: ctx["oi"] for sym, ctx in hl_ctx.items()
               if sym in {a["symbol"] for a in analyses}} \
        | {"_ts": now.isoformat()}

    # Retain/reflect: diff against the previous retained snapshot
    # (if any) BEFORE writing this run's snapshot.
    snap_dir = plan["snapshot_dir"]
    changes = None
    try:
        prev = previous_snapshot(snap_dir)
    except SnapshotError as e:
        print(f"   WARNING: previous snapshot unreadable, diff skipped: {e}")
        prev = None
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
        "data_quality": {**coverage, "warnings": data_warnings},
        "skipped": skipped,
        "oi_prev": oi_prev,
        "changes_since_previous": changes,
        "dry_run": bool(args.dry_run),
    }
    if prev is not None:
        changes = compare(prev[1], canonical(data))
        data["changes_since_previous"] = changes
        print(f"   changes vs previous run: "
              f"{len(changes['direction_changes'])} direction, "
              f"{len(changes['score_changes'])} score, "
              f"{changes['unchanged']} unchanged")
    written = persist_run(data, args.out, now, oi_data,
                          dry_run=args.dry_run)
    if args.dry_run:
        print("\n--- report preview (not written) ---")
        print(build_markdown(data))
        print("--- end preview ---")

    dt = time.time() - t0
    print(f"\nDONE in {dt:.0f}s — LONG {len(longs)} SHORT {len(shorts)} "
          f"WAIT {len(waits)} WATCH {len(watch)} GAINERS {len(gainers)}")
    label = "WOULD WRITE" if args.dry_run else "WROTE"
    print(f"  {label}: {written['markdown']}")
    print(f"  {label}: {written['json']}")
    print(f"  {label}: {written['snapshot']}")
    if args.dry_run:
        print("  DRY RUN complete — no files written, output directory "
              "untouched.")
    return data


def main(argv=None):
    args = parse_args(argv)
    if args.dry_run and args.compare:
        print("error: --dry-run applies to a scan; --compare is already "
              "read-only unless --compare-out is given", file=sys.stderr)
        return 2
    if args.history and args.compare:
        print("error: --history and --compare are separate offline "
              "modes; pick one", file=sys.stderr)
        return 2
    if args.dry_run and args.history:
        print("error: --dry-run applies to a scan; --history is "
              "already read-only unless --history-out is given",
              file=sys.stderr)
        return 2
    if args.compare:
        return run_compare(args)
    if args.history:
        return run_history(args)
    if args.min_score < 1 or args.min_score > 7:
        print("error: --min-score must be 1-7", file=sys.stderr)
        return 2
    run(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
