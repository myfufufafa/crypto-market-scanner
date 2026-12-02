"""Technical indicators for crypto-market-scanner.

Pure functions over OHLC candle dicts (``{"o","h","l","c","v"}``).
Standard library only. No network, no state, no look-ahead: every
indicator is computed from candles at or before the bar it describes.
"""

import math


def ema_series(closes, span):
    """Full EMA series (seeded with the SMA of the first ``span`` closes).

    Returns a list the same length as ``closes``; entries before the
    seed bar are ``None``.
    """
    if len(closes) < span:
        return [None] * len(closes)
    k = 2.0 / (span + 1)
    out = [None] * len(closes)
    seed = sum(closes[:span]) / span
    out[span - 1] = seed
    prev = seed
    for i in range(span, len(closes)):
        prev = closes[i] * k + prev * (1 - k)
        out[i] = prev
    return out


def ema_last(closes, span):
    """Most recent EMA value, or ``None`` when there is not enough data."""
    series = ema_series(closes, span)
    return series[-1] if series and series[-1] is not None else None


def rsi_last(closes, period=14):
    """Wilder's RSI of the most recent close (``None`` if too few bars)."""
    if len(closes) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, period + 1):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    for i in range(period + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        avg_gain = (avg_gain * (period - 1) + max(d, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-d, 0.0)) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def macd_last(closes):
    """``(macd, signal, histogram)`` of the most recent close.

    Classic 12/26/9. Needs at least 35 closes; ``None`` otherwise.
    """
    if len(closes) < 35:
        return None
    e12 = ema_series(closes, 12)
    e26 = ema_series(closes, 26)
    macd = [None if (a is None or b is None) else a - b
            for a, b in zip(e12, e26)]
    first = next(i for i, v in enumerate(macd) if v is not None)
    signal = ema_series(macd[first:], 9)
    if signal[-1] is None or macd[-1] is None:
        return None
    return (macd[-1], signal[-1], macd[-1] - signal[-1])


def atr_last(candles, period=14):
    """Wilder's ATR of the most recent candle (``None`` if too few bars)."""
    if len(candles) < period + 1:
        return None
    true_ranges = []
    for i in range(1, len(candles)):
        h, low, prev_close = candles[i]["h"], candles[i]["l"], candles[i - 1]["c"]
        true_ranges.append(max(h - low, abs(h - prev_close), abs(low - prev_close)))
    if len(true_ranges) < period:
        return None
    atr = sum(true_ranges[:period]) / period
    for tr in true_ranges[period:]:
        atr = (atr * (period - 1) + tr) / period
    return atr


def swing_levels(candles, lookback=50):
    """Support/resistance from 3-bar pivots plus lookback high/low."""
    seg = candles[-lookback:] if len(candles) >= lookback else candles
    highs = [c["h"] for c in seg]
    lows = [c["l"] for c in seg]
    pivot_highs, pivot_lows = [], []
    for i in range(1, len(seg) - 1):
        if seg[i]["h"] > seg[i - 1]["h"] and seg[i]["h"] >= seg[i + 1]["h"]:
            pivot_highs.append(seg[i]["h"])
        if seg[i]["l"] < seg[i - 1]["l"] and seg[i]["l"] <= seg[i + 1]["l"]:
            pivot_lows.append(seg[i]["l"])
    return {
        "res_lookback": max(highs) if highs else None,
        "sup_lookback": min(lows) if lows else None,
        "pivot_highs": sorted(pivot_highs, reverse=True)[:3],
        "pivot_lows": sorted(pivot_lows)[:3],
    }


def nearest_level(price, levels, side):
    """Nearest level above (``side="above"``) or below the price."""
    vals = [v for v in levels if v is not None]
    if side == "above":
        cands = [v for v in vals if v > price]
        return min(cands) if cands else None
    cands = [v for v in vals if v < price]
    return max(cands) if cands else None


def fmt(x, dec=None):
    """Adaptive price formatting (cheap coins need more decimals)."""
    if x is None:
        return "UNKNOWN"
    if dec is None:
        ax = abs(x)
        dec = 2 if ax >= 10 else (4 if ax >= 1 else (6 if ax >= 0.01 else 8))
    if abs(x) >= 1000:
        return f"{x:,.{dec}f}"
    return f"{x:.{dec}f}"


def pct(x):
    """Fraction -> signed percent string, ``None`` -> UNKNOWN."""
    return "UNKNOWN" if x is None else f"{x * 100:+.2f}%"
