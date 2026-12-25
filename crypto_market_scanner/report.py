"""Markdown + JSON report rendering for crypto-market-scanner."""

import json

from .indicators import fmt, pct
from .snapshot import render_markdown as render_changes


def build_markdown(data):
    """Render the full human-readable report from the ``data`` dict."""
    ts = data["generated_local"]
    reach = data["binance_reachability"]
    regime = data["regime"]
    gate = data["btc_gate"]
    counts = data["counts"]
    signals = data["signals"]
    action = [s for s in signals if s["direction"] in ("LONG", "SHORT")]
    waits = [s for s in signals if s["direction"] == "WAIT"]
    conf_order = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
    action.sort(key=lambda s: (conf_order.get(s["confidence"], 9), -s["score"]))

    lines = []
    lines.append(f"# Crypto Entry Signals — {ts}\n")
    lines.append("**Analysis only — NOT financial advice, and this tool NEVER "
                 "places orders.** Signals can be wrong; always verify before "
                 "acting. Confidence HIGH/MEDIUM/LOW measures indicator "
                 "alignment, not win probability.\n")
    lines.append("## Data sources (this run)\n")
    lines.append(f"- Binance REST API: spot ping `{reach.get('spot_ping')}`, "
                 f"futures ping `{reach.get('fapi_ping')}`. "
                 "Binance funding = UNKNOWN when the API is geo-blocked.")
    lines.append("- Market-cap ranking + Binance spot listing check: "
                 "**CoinGecko** (`/coins/markets`, `/exchanges/binance/tickers`).")
    lines.append("- TA (4H/1H candles), hourly funding, OI, 24h volume: "
                 "**Hyperliquid** (`candleSnapshot`, `metaAndAssetCtxs`). "
                 "Hyperliquid prices broadly track Binance.")
    lines.append(f"- Universe: top-{data['universe_n']} market cap ∩ Binance "
                 f"spot listing = **{data['universe_effective']} coins** "
                 f"(ex stable/wrapped); fully analysed: **{data['analyzed']}**; "
                 f"no Hyperliquid candles: {len(data['no_candles'])}. "
                 "Binance-listed coins without a Hyperliquid perp cannot be "
                 "TA-scanned (Binance API geo-blocked from this network).")
    dq = data.get("data_quality")
    if dq:
        pct_s = (f"{dq['coverage_pct_of_scannable']}%"
                 if dq["coverage_pct_of_scannable"] is not None else "n/a")
        lines.append(f"- Data coverage: **{dq['verdict']}** — analysed "
                     f"{dq['analyzed']} of {dq['scannable']} scannable "
                     f"coins ({pct_s}); {dq['degraded_series']} series "
                     "with data-quality warnings (gaps/stale/out-of-order; "
                     "named per coin in the JSON `data_quality.warnings`). "
                     "A degraded or poor verdict means signals may be "
                     "missing, not that none exist.")
    oi_prev = data.get("oi_prev") or {}
    oi_keys = [k for k in oi_prev if k != "_ts"]
    oi_note = ("OI change = vs previous run's snapshot "
               f"({str(oi_prev.get('_ts', '?'))[:16]} — only meaningful when "
               "runs are far enough apart)"
               if oi_keys else
               "OI change = UNKNOWN on the first run (OI snapshot just saved)")
    lines.append(f"- Primary timeframe **4H**, confirmation **1H**. SL/TP from "
                 f"ATR(14) 4H: risk = 1.5 ATR; TP1 = +2R, TP2 = +3R. {oi_note}.\n")
    if regime:
        lines.append("## BTC regime (short-horizon proxy)\n")
        lines.append(f"**{regime['zone']} — score {regime['score']}/100.** "
                     + "; ".join(regime["notes"]) + ".")
        lines.append("_Note: this is a 4H + breadth + funding proxy, NOT a "
                     "daily 6-component regime model (that needs 200 days of "
                     "daily closes)._")
        if gate:
            if gate == "block_long":
                lines.append("**Gate active: LONG alts with score <6 are blocked "
                             "(strong BTC 4H downtrend); HIGH LONGs (6-7/7) still "
                             "pass, flagged AGAINST BTC GATE.**\n")
            else:
                lines.append("**Gate active: SHORT alts with score <6 are blocked "
                             "(strong BTC 4H uptrend); HIGH SHORTs (6-7/7) still "
                             "pass, flagged AGAINST BTC GATE.**\n")
        else:
            lines.append("BTC gate not active.\n")
    if data.get("changes_since_previous"):
        lines.append(render_changes(data["changes_since_previous"]))
    lines.append(f"## Summary: LONG {counts['LONG']} · SHORT {counts['SHORT']} · "
                 f"WAIT {counts['WAIT']} · long watchlist {counts['LONG_WATCH']} · "
                 f"top gainers {counts['TOP_GAINERS']}\n")
    if action:
        lines.append("## Action signals\n")
        for s in action:
            a = s["analysis"]
            lines.append(f"### {s['direction']} {s['symbol']} — {s['confidence']} "
                         f"(score {s['score']}/7, setup {s.get('setup')})\n")
            lines.append(f"- Entry: **{fmt(s['entry_lo'])} – {fmt(s['entry_hi'])}** "
                         f"(current price {fmt(a['price'])})")
            lines.append(f"- SL: **{fmt(s['sl'])}** (1.5 ATR; ATR4 {fmt(s['atr4'])}) · "
                         f"TP1: **{fmt(s['tp1'])}** · TP2: **{fmt(s['tp2'])}**")
            lines.append(f"- Invalidation: {s['invalidation']}")
            lines.append(f"- Reason: {s['reason']}")
            if s.get("data_warnings"):
                lines.append("- Data warnings: "
                             + "; ".join(s["data_warnings"]))
            f8 = a["funding_h"] * 8 * 100 if a["funding_h"] is not None else None
            rsi4_s = f"{a['rsi4']:.0f}" if a["rsi4"] is not None else "UNKNOWN"
            rsi1_s = f"{a['rsi1']:.0f}" if a["rsi1"] is not None else "UNKNOWN"
            f8_s = f"{f8:+.3f}%/8h" if f8 is not None else "UNKNOWN"
            lines.append(f"- Context: market-cap rank #{s['rank']} · RSI 4H {rsi4_s} · "
                         f"RSI 1H {rsi1_s} · support {fmt(a['sup_near'])} · "
                         f"resistance {fmt(a['res_near'])} · 24h "
                         f"{pct(a['chg24_pct'] / 100 if a['chg24_pct'] is not None else None)} · "
                         f"Hyperliquid funding {f8_s}\n")
    else:
        lines.append("_No LONG/SHORT signals in this run — all WAIT._\n")
    lines.append("## Long watchlist — potential upside (not entry signals)\n")
    if data["long_watch"]:
        lines.append("These coins are not entry-ready yet (LONG score <5, "
                     "blocked by the gate, or extended), but their structure "
                     "leans long — watch them; enter only if the score rises "
                     "to >=5 with a full setup (entry/SL/TP computed then).")
        for w in data["long_watch"]:
            f8 = (f"{w['funding_8h_pct']:+.3f}%/8h"
                  if w["funding_8h_pct"] is not None else "UNKNOWN")
            rsi_s = f"{w['rsi4']:.0f}" if w["rsi4"] is not None else "UNKNOWN"
            lines.append(f"- **{w['symbol']}** (LONG {w['long_score']}/SHORT "
                         f"{w['short_score']}, price {fmt(w['price'])}, RSI4 "
                         f"{rsi_s}, Hyperliquid funding {f8}, support "
                         f"{fmt(w['sup_near'])}, resistance {fmt(w['res_near'])}): "
                         f"{w['why']}")
        lines.append("")
    else:
        lines.append("_No coins on the long watchlist in this run._\n")
    lines.append("## Top gainers — watch (not entry signals)\n")
    if data.get("gainers_disabled"):
        lines.append("_Gainer pool disabled for this run (`--no-gainers`)._\n")
    elif data["top_gainers"]:
        lines.append("Coins up >=5% in the last 24h — watch the move. Pool: "
                     "CoinGecko top-1000 (including coins outside Binance and "
                     "without a Hyperliquid perp — for those, TA/RSI is "
                     "unavailable, only price is tracked). Do not chase price: "
                     "enter only on a pullback + full setup (score >=5). "
                     "RSI4 >=70 = hot/overbought, correction-prone.")
        for g in data["top_gainers"]:
            f8 = (f"{g['funding_8h_pct']:+.3f}%/8h"
                  if g.get("funding_8h_pct") is not None else "—")
            rsi_s = f"{g['rsi4']:.0f}" if g.get("rsi4") is not None else "—"
            tag = "" if g.get("binance_listed", True) else " (not on Binance)"
            hot = " — HOT (RSI4 >=70, correction-prone)" if g["hot"] else ""
            extreme = (f" — EXTREME PUMP +{g['chg24_pct']:.0f}%/24h, very high "
                       "reversal risk") if g.get("extreme") else ""
            mcap_s = f"${g['mcap'] / 1e6:,.0f}M" if g.get("mcap") else "?"
            vol_s = f"${g['vol24'] / 1e6:,.0f}M" if g.get("vol24") else "?"
            lines.append(f"- **{g['symbol']}** (+{g['chg24_pct']:.2f}%/24h, price "
                         f"{fmt(g['price'])}, market-cap rank #{g['rank']}, mcap "
                         f"{mcap_s}, vol24 {vol_s}, RSI4 {rsi_s}, Hyperliquid "
                         f"funding {f8}){tag}{hot}{extreme}")
        lines.append("")
    else:
        lines.append("_No coin up >=5% in 24h in this run._\n")
    lines.append("## WAIT (short reason)\n")
    for s in sorted(waits, key=lambda x: -x["score"])[:25]:
        lines.append(f"- **{s['symbol']}** (LONG {s['analysis']['long_score']}/"
                     f"SHORT {s['analysis']['short_score']}): {s['reason']}")
    if len(waits) > 25:
        lines.append(f"- ...and {len(waits) - 25} more WAITs (see JSON).")
    lines.append("\n## Not analysed (no Hyperliquid candles)\n")
    for sym, why in data["no_candles"]:
        lines.append(f"- {sym}: {why}")
    lines.append("\n## Skipped from universe\n")
    for sym, why in data["skipped"]:
        lines.append(f"- {sym}: {why}")
    lines.append("\n---\n_Generated by `crypto-market-scanner` (stdlib only). "
                 "Data: CoinGecko + Hyperliquid. Binance API geo-blocked from "
                 "this network — Binance funding UNKNOWN. Always re-verify "
                 "price/entry before acting._\n")
    return "\n".join(lines) + "\n"


def build_json(data):
    """Machine-readable report (same content, minus full analysis blobs
    inside signals — the per-coin analysis stays in the Markdown)."""
    out = {k: v for k, v in data.items() if k not in ("oi_prev",)}
    out["signals"] = [{k: v for k, v in s.items() if k != "analysis"}
                      for s in data["signals"]]
    return json.dumps(out, indent=1, default=str)
