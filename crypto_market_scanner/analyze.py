"""Signal analysis for crypto-market-scanner.

Method (4H primary, 1H confirmation):
- Direction score 0-7 per side: EMA trend stack (0-2), RSI window,
  MACD histogram sign, volume confirmation, extreme-funding contrarian
  edge, 1H confirmation.
- LONG/SHORT at score >= 5 with a strictly higher score than the other
  side; score 4 with a lead is a LOW-confidence signal.
- A BTC-regime gate blocks weak counter-trend alt signals (score < 6);
  strong setups (score >= 6) pass through, flagged as against-the-gate.
- Entry/SL/TP are ATR(14)-based: risk = 1.5 ATR, TP1 = +2R, TP2 = +3R.
- Coins too extended from EMA20 (> 2 ATR) are WAIT — do not chase.

Scores measure indicator alignment, NOT win probability. Nothing here
is financial advice, and the scanner never places orders.
"""

from .indicators import (
    atr_last, ema_last, fmt, macd_last, nearest_level, pct,
    rsi_last, swing_levels,
)


def analyze_coin(sym, c4, c1, hl):
    """TA on 4H candles (primary) + 1H candles (confirmation)."""
    closes4 = [c["c"] for c in c4]
    closes1 = [c["c"] for c in c1]
    price = closes4[-1]
    e20 = ema_last(closes4, 20)
    e50 = ema_last(closes4, 50)
    e200 = ema_last(closes4, 200)
    e50_1h = ema_last(closes1, 50)
    rsi4 = rsi_last(closes4, 14)
    rsi1 = rsi_last(closes1, 14)
    macd = macd_last(closes4)
    atr = atr_last(c4, 14)
    vols4 = [c["v"] for c in c4]
    # The last bar is still forming (incomplete volume) — use the last
    # completed bar for volume comparison.
    vol_avg20 = sum(vols4[-22:-2]) / 20 if len(vols4) > 22 else None
    vol_ratio = (vols4[-2] / vol_avg20) if vol_avg20 else None
    last_closed = c4[-2] if len(c4) >= 2 else c4[-1]
    sw = swing_levels(c4, 50)
    levels = [v for v in (sw["res_lookback"], sw["sup_lookback"])
              + tuple(sw["pivot_highs"]) + tuple(sw["pivot_lows"])
              if v is not None]
    res_near = nearest_level(price, levels, "above")
    sup_near = nearest_level(price, levels, "below")
    chg24 = ((price / closes1[-25]) - 1) * 100 if len(closes1) >= 25 else None
    hi500 = max(c["h"] for c in c1) if c1 else None
    dd_from_hi = ((price / hi500) - 1) * 100 if hi500 else None

    # --- direction scores (0-7 per side) ---
    long_s = short_s = 0
    # L1: 4H trend stack (0-2)
    if e20 and e50 and e200:
        if price > e20 > e50 > e200:
            long_s += 2
        elif price > e50 > e200:
            long_s += 1
        if price < e20 < e50 < e200:
            short_s += 2
        elif price < e50 < e200:
            short_s += 1
    # L2: RSI 4H
    if rsi4 is not None:
        if 30 <= rsi4 <= 60:
            long_s += 1
        if 40 <= rsi4 <= 70:
            short_s += 1
    # L3: MACD 4H histogram
    if macd:
        if macd[2] > 0:
            long_s += 1
        elif macd[2] < 0:
            short_s += 1
    # L4: volume — last completed 4H bar in the signal's direction,
    # volume above its 20-bar average
    if vol_ratio and vol_ratio > 1.2:
        if last_closed["c"] > last_closed["o"]:
            long_s += 1
        elif last_closed["c"] < last_closed["o"]:
            short_s += 1
    # L5: Hyperliquid funding (per hour) — only counts when EXTREME
    # (contrarian). Neutral funding scores 0 for both sides: an earlier
    # version awarded +1 to both, inflating every score.
    f = hl.get("funding_h") if hl else None
    if f is not None:
        if f < -0.0001:    # shorts pay (crowded short) -> long edge
            long_s += 1
        if f > 0.0002:     # longs pay a lot (crowded long) -> short edge
            short_s += 1
    # L6: 1H confirmation
    if e50_1h and rsi1 is not None:
        if price > e50_1h and 40 <= rsi1 <= 65:
            long_s += 1
        if price < e50_1h and 35 <= rsi1 <= 60:
            short_s += 1

    return {
        "symbol": sym, "price": price,
        "ema20_4h": e20, "ema50_4h": e50, "ema200_4h": e200, "ema50_1h": e50_1h,
        "rsi4": rsi4, "rsi1": rsi1,
        "macd": macd, "atr4": atr, "vol_ratio": vol_ratio,
        "res_near": res_near, "sup_near": sup_near,
        "res_50": sw["res_lookback"], "sup_50": sw["sup_lookback"],
        "chg24_pct": chg24, "dd_from_500h_hi_pct": dd_from_hi,
        "funding_h": f, "long_score": long_s, "short_score": short_s,
        "n4": len(c4), "n1": len(c1),
    }


def build_signal(a, btc_gate, hl, oi_prev, min_score=5):
    """Score -> LONG/SHORT/WAIT with entry/SL/TP. ``btc_gate`` is
    ``"block_long"`` / ``"block_short"`` / ``None``. ``min_score`` is the
    threshold for an action signal (default 5); one point below it with
    a lead still yields a LOW-confidence signal."""
    sym, price, atr = a["symbol"], a["price"], a["atr4"]
    long_s, short_s = a["long_score"], a["short_score"]
    direction, score, conf = "WAIT", max(long_s, short_s), None
    if long_s >= min_score and long_s > short_s:
        direction, score = "LONG", long_s
    elif short_s >= min_score and short_s > long_s:
        direction, score = "SHORT", short_s
    elif ((long_s == min_score - 1 and long_s > short_s)
          or (short_s == min_score - 1 and short_s > long_s)):
        direction = "LONG" if long_s == min_score - 1 else "SHORT"
        score = min_score - 1
    # BTC gate: weak counter-trend setups (score < 6) are blocked; strong
    # setups (score >= 6) pass through, flagged as against-the-gate.
    against_gate = False
    if direction == "LONG" and btc_gate == "block_long":
        if score >= 6:
            against_gate = True
        else:
            return {"symbol": sym, "direction": "WAIT", "score": score,
                    "confidence": None,
                    "reason": "GATE: strong BTC downtrend — long alt with score <6 blocked",
                    "analysis": a}
    if direction == "SHORT" and btc_gate == "block_short":
        if score >= 6:
            against_gate = True
        else:
            return {"symbol": sym, "direction": "WAIT", "score": score,
                    "confidence": None,
                    "reason": "GATE: strong BTC uptrend — short alt with score <6 blocked",
                    "analysis": a}
    if direction == "WAIT":
        return {"symbol": sym, "direction": "WAIT", "score": score,
                "confidence": None,
                "reason": f"LONG score {long_s}/7, SHORT {short_s}/7 — no dominant direction",
                "analysis": a}
    # Extended filter: price too far from EMA20 — wait for a pullback /
    # bounce instead of chasing (avoids SL landing inside the entry zone).
    if atr and a["ema20_4h"]:
        dist_atr = (price - a["ema20_4h"]) / atr
        if direction == "LONG" and dist_atr > 2:
            return {"symbol": sym, "direction": "WAIT", "score": score,
                    "confidence": None,
                    "reason": f"too extended above EMA20 (+{dist_atr:.1f} ATR) — wait for pullback",
                    "analysis": a}
        if direction == "SHORT" and dist_atr < -2:
            return {"symbol": sym, "direction": "WAIT", "score": score,
                    "confidence": None,
                    "reason": f"too extended below EMA20 ({dist_atr:.1f} ATR) — wait for a bounce to resistance",
                    "analysis": a}
    conf = "HIGH" if score >= 6 else ("MEDIUM" if score >= min_score else "LOW")
    # Setup: breakout if price already cleared the prior 50-bar level.
    breakout = False
    if direction == "LONG" and a["res_50"] and price >= a["res_50"] * 0.999:
        breakout = True
    if direction == "SHORT" and a["sup_50"] and price <= a["sup_50"] * 1.001:
        breakout = True
    setup = "breakout" if breakout else "pullback/continuation"
    # Entry zone, SL/TP from ATR (risk = 1.5 ATR).
    risk = 1.5 * atr if atr else None
    if risk is None or risk <= 0:
        return {"symbol": sym, "direction": "WAIT", "score": score,
                "confidence": None, "reason": "ATR UNKNOWN — cannot compute SL/TP",
                "analysis": a}
    if direction == "LONG":
        ema20 = a["ema20_4h"] or price
        sup = a["sup_near"] or ema20
        lo = max(min(price, ema20), sup) if sup < price else min(price, ema20)
        lo = max(lo, price - atr)  # entry zone at most 1 ATR from current price
        hi = price
        mid = (lo + hi) / 2
        sl = mid - risk
        tp1, tp2 = mid + 2 * risk, mid + 3 * risk
        inval = f"4H close below SL {fmt(sl)}"
    else:
        ema20 = a["ema20_4h"] or price
        res = a["res_near"] or ema20
        hi = min(max(price, ema20), res) if res > price else max(price, ema20)
        hi = min(hi, price + atr)  # entry zone at most 1 ATR from current price
        lo = price
        mid = (lo + hi) / 2
        sl = mid + risk
        tp1, tp2 = mid - 2 * risk, mid - 3 * risk
        inval = f"4H close above SL {fmt(sl)}"
    oi = hl.get("oi") if hl else None
    oi_chg = None
    if oi is not None and oi_prev and sym in oi_prev and oi_prev[sym]:
        oi_chg = (oi / oi_prev[sym] - 1) * 100
    f8 = (a["funding_h"] * 8 * 100) if a["funding_h"] is not None else None
    parts = []
    if against_gate:
        parts.append("AGAINST BTC GATE — only 6-7/7 setups pass; higher risk")
    parts += [
        f"4H trend {'bull' if long_s > short_s else 'bear'} (score {score}/7)",
        f"RSI4 {a['rsi4']:.0f}" if a["rsi4"] is not None else "RSI4 UNKNOWN",
        f"MACD hist {a['macd'][2]:+.4f}" if a["macd"] else "MACD UNKNOWN",
        f"vol {a['vol_ratio']:.1f}x average" if a["vol_ratio"] else "vol UNKNOWN",
        f"funding {f8:+.3f}%/8h" if f8 is not None else "funding UNKNOWN",
        f"OI {oi_chg:+.1f}% vs previous snapshot" if oi_chg is not None
        else "OI change UNKNOWN (first snapshot)",
        f"setup {setup}",
    ]
    return {
        "symbol": sym, "direction": direction, "score": score,
        "confidence": conf, "setup": setup,
        "against_btc_gate": against_gate,
        "entry_lo": round(lo, 6), "entry_hi": round(hi, 6),
        "sl": round(sl, 6), "tp1": round(tp1, 6), "tp2": round(tp2, 6),
        "risk_atr": round(risk, 6), "atr4": round(atr, 6),
        "invalidation": inval,
        "reason": "; ".join(parts),
        "analysis": a,
    }


def btc_regime(btc_a, analyses, hl_ctx):
    """Short-horizon BTC regime proxy (4H trend + breadth + funding +
    drawdown). Scores 0-100: >= 65 BULLISH, < 40 BEARISH, else NEUTRAL.

    This is a proxy, NOT a daily 6-component regime model (that needs
    200 days of daily closes).
    """
    score = 0
    notes = []
    # BTC 4H trend (40)
    long_s, short_s = btc_a["long_score"], btc_a["short_score"]
    if long_s >= 6:
        score += 40; notes.append("BTC 4H trend strongly bullish")
    elif long_s >= 4:
        score += 30; notes.append("BTC 4H trend moderately bullish")
    elif short_s >= 6:
        score += 5; notes.append("BTC 4H trend strongly bearish")
    elif short_s >= 4:
        score += 15; notes.append("BTC 4H trend moderately bearish")
    else:
        score += 20; notes.append("BTC 4H trend mixed")
    # Breadth: % of coins above EMA50 4H (25)
    above = [a for a in analyses if a["ema50_4h"] and a["price"] > a["ema50_4h"]]
    breadth = len(above) / len(analyses) * 100 if analyses else 0
    score += round(breadth * 0.25)
    notes.append(f"breadth {breadth:.0f}% of coins above EMA50 4H")
    # Average universe funding (15)
    syms = {a["symbol"] for a in analyses}
    fs = [hl_ctx[s]["funding_h"] for s in hl_ctx if s in syms]
    avg_f = sum(fs) / len(fs) if fs else None
    if avg_f is None:
        notes.append("average funding UNKNOWN")
    elif -0.0001 <= avg_f <= 0.0001:
        score += 15; notes.append(f"average funding neutral ({avg_f * 8 * 100:+.3f}%/8h)")
    elif avg_f > 0.0003:
        score += 5; notes.append(f"average funding hot long ({avg_f * 8 * 100:+.3f}%/8h)")
    elif avg_f < -0.0001:
        score += 12; notes.append(f"average funding washed out ({avg_f * 8 * 100:+.3f}%/8h)")
    else:
        score += 10; notes.append(f"average funding somewhat long ({avg_f * 8 * 100:+.3f}%/8h)")
    # BTC drawdown from 500h high (20)
    dd = btc_a["dd_from_500h_hi_pct"]
    if dd is None:
        notes.append("BTC drawdown UNKNOWN")
    elif dd > -5:
        score += 20; notes.append(f"BTC {dd:.1f}% from 500h high")
    elif dd > -10:
        score += 15; notes.append(f"BTC {dd:.1f}% from 500h high")
    elif dd > -20:
        score += 10; notes.append(f"BTC {dd:.1f}% from 500h high")
    else:
        score += 5; notes.append(f"BTC {dd:.1f}% from 500h high")
    zone = "BULLISH" if score >= 65 else ("BEARISH" if score < 40 else "NEUTRAL")
    return {"score": score, "zone": zone, "breadth_pct": round(breadth, 1),
            "avg_funding_h": avg_f, "notes": notes}


def long_watchlist(signals, max_n=10):
    """WAIT coins leaning long — watch, NOT entry signals.

    A coin qualifies when it leans long (LONG score >= 3 and above SHORT),
    is oversold near support, has very negative funding (crowded short),
    or its LONG was blocked by the BTC gate / extension filter.
    Entry only if the score later reaches >= 5 with a full setup.
    """
    def whys(a, sig):
        out = []
        long_s, short_s = a["long_score"], a["short_score"]
        if long_s >= 3 and long_s > short_s:
            out.append(f"LONG score {long_s}/7 > SHORT {short_s}/7")
        f = a["funding_h"]
        if f is not None and f < -0.0002:
            out.append(f"very negative funding ({f * 8 * 100:+.2f}%/8h) — crowded short, squeeze potential")
        if (a["rsi4"] is not None and a["rsi4"] <= 35 and a["sup_near"] is not None
                and a["atr4"] and a["price"] - a["sup_near"] <= a["atr4"]):
            out.append(f"RSI4 {a['rsi4']:.0f} oversold + price near support {fmt(a['sup_near'])}")
        reason = sig.get("reason") or ""
        if "too extended above EMA20" in reason:
            out.append("strong LONG trend but price extended — watch for a pullback to EMA20")
        if "GATE" in reason:
            out.append("LONG blocked by BTC gate — watch if BTC turns")
        return out

    watch = []
    for sig in signals:
        if sig["direction"] != "WAIT":
            continue
        a = sig["analysis"]
        why = whys(a, sig)
        if not why:
            continue
        watch.append({
            "symbol": a["symbol"],
            "long_score": a["long_score"], "short_score": a["short_score"],
            "price": round(a["price"], 6),
            "rsi4": round(a["rsi4"], 1) if a["rsi4"] is not None else None,
            "funding_8h_pct": round(a["funding_h"] * 8 * 100, 3)
            if a["funding_h"] is not None else None,
            "sup_near": a["sup_near"], "res_near": a["res_near"],
            "why": "; ".join(why),
        })
    watch.sort(key=lambda w: (-w["long_score"],
                              w["rsi4"] if w["rsi4"] is not None else 99))
    return watch[:max_n]


def top_gainers(pool, analyses_by_sym, bases, max_n=5,
                min_chg24=5.0, min_mcap=10_000_000, min_vol24=1_000_000):
    """Coins up >= 5% in 24h — watchlist, NOT entry signals.

    Pool is the CoinGecko top-1000 (not just coins with TA data): a
    pumping small/mid-cap may be outside Binance and without a
    Hyperliquid perp. Quality filters (market cap, 24h volume) keep out
    illiquid dust. RSI/funding are included only when TA data exists.
    """
    out = []
    for c in pool:
        chg = c.get("chg24")
        if chg is None or chg < min_chg24:
            continue
        if (c.get("mcap") or 0) < min_mcap:
            continue
        if (c.get("vol24") or 0) < min_vol24:
            continue
        sym = c["symbol"]
        a = analyses_by_sym.get(sym)
        out.append({
            "symbol": sym,
            "price": round(c["price"], 6) if c.get("price") is not None else None,
            "chg24_pct": round(chg, 2),
            "rsi4": round(a["rsi4"], 1) if a and a["rsi4"] is not None else None,
            "funding_8h_pct": round(a["funding_h"] * 8 * 100, 3)
            if a and a["funding_h"] is not None else None,
            "rank": c["rank"],
            "mcap": c["mcap"], "vol24": c["vol24"],
            "binance_listed": sym in bases,
            "hot": bool(a and a["rsi4"] is not None and a["rsi4"] >= 70),
            "extreme": bool(chg >= 100.0),
        })
    out.sort(key=lambda g: -g["chg24_pct"])
    return out[:max_n]
