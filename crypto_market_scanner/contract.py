"""Upstream payload contracts: validate before indicators trust the data.

Pattern learned from ``kalil0321/reverse-api-engineer`` (MIT): a client
is derived from the traffic a site *actually* sends, its saved
configuration is re-validated before a session starts, and an offline
``doctor`` preflight refuses unsupported setups instead of failing
halfway through. Rewritten here for market data: the Hyperliquid
payload shape is an explicit contract, checked on every fetch, and
drift is named — never silently coerced, sorted away, or truncated.

Two severities, deliberately different:

- **Contract violations raise** :class:`ContractError` — the payload
  cannot be what it claims to be (not a list, missing keys, booleans
  or non-finite numbers where prices belong, non-positive prices,
  negative volume, OHLC bars that contradict themselves, duplicate
  timestamps, bars from the future, a ``metaAndAssetCtxs`` reply whose
  two halves have different lengths). The coin is skipped with the
  reason recorded; indicators never see the data. The old code either
  crashed on a bare ``float()`` conversion or, worse, ``zip``-truncated
  a mismatched context reply without a word.
- **Data-quality warnings are returned** alongside usable candles —
  gaps (missing bars distort what "EMA20" means), irregular spacing,
  out-of-order rows, misaligned bucket starts, a stale last bar. The
  coin is still analysed, but the warning travels with its signal and
  caps the run's coverage verdict: a degraded run must not present
  itself as a complete one.

Extra keys in a row are allowed (Hyperliquid sends ``T``/``n``/``s``/
``i`` alongside the OHLCV fields); required keys may not be absent.
Numeric strings are accepted because that is what the API sends;
booleans are not numbers here, and ``"nan"``/``"inf"`` are not prices.
"""

from __future__ import annotations

import math

INTERVAL_MS = {"1h": 3_600_000, "4h": 14_400_000}

# A bucket start may sit slightly ahead of our clock; more than this
# and the bar claims to be from the future.
FUTURE_SKEW_MS = 60_000

CANDLE_KEYS = ("t", "o", "h", "l", "c", "v")
CTX_FIELDS = ("funding", "openInterest", "dayNtlVlm", "markPx",
              "prevDayPx")


class ContractError(ValueError):
    """The upstream payload broke its contract; do not analyse it."""


def _number(value, what):
    """One finite number from an int/float/numeric string, or raise."""
    if isinstance(value, bool) or value is None:
        raise ContractError(f"{what} is not a number: {value!r}")
    if isinstance(value, (int, float)):
        out = float(value)
    elif isinstance(value, str):
        try:
            out = float(value.strip())
        except ValueError:
            raise ContractError(f"{what} is not a number: {value!r}")
    else:
        raise ContractError(
            f"{what} is not a number: {type(value).__name__}")
    if not math.isfinite(out):
        raise ContractError(f"{what} is not finite: {value!r}")
    return out


def validate_candles(raw, interval, now_ms=None):
    """Validate one ``candleSnapshot`` reply.

    Returns ``(candles, warnings)``: normalised
    ``{"t", "o", "h", "l", "c", "v"}`` dicts sorted oldest-first, and
    a list of data-quality warning strings (possibly empty). Raises
    :class:`ContractError` on any contract violation. ``now_ms``
    enables the future/stale checks; omit it for offline fixtures.
    """
    if interval not in INTERVAL_MS:
        raise ContractError(f"unknown interval {interval!r}")
    step = INTERVAL_MS[interval]
    if not isinstance(raw, list):
        raise ContractError(
            f"candle payload must be a list, got {type(raw).__name__}")
    if not raw:
        return [], ["empty candle payload (no bars returned)"]

    candles = []
    for i, row in enumerate(raw):
        if not isinstance(row, dict):
            raise ContractError(
                f"candle row {i} must be an object, "
                f"got {type(row).__name__}")
        missing = [k for k in CANDLE_KEYS if k not in row]
        if missing:
            raise ContractError(
                f"candle row {i} missing keys: {', '.join(missing)}")
        t_num = _number(row["t"], f"candle row {i} 't'")
        if t_num != int(t_num) or t_num <= 0:
            raise ContractError(
                f"candle row {i} 't' is not a positive epoch-ms "
                f"integer: {row['t']!r}")
        bar = {"t": int(t_num)}
        for key in ("o", "h", "l", "c"):
            bar[key] = _number(row[key], f"candle row {i} '{key}'")
            if bar[key] <= 0:
                raise ContractError(
                    f"candle row {i} '{key}' is not positive: "
                    f"{row[key]!r}")
        bar["v"] = _number(row["v"], f"candle row {i} 'v'")
        if bar["v"] < 0:
            raise ContractError(
                f"candle row {i} 'v' is negative: {row['v']!r}")
        tol = 1e-12 * max(bar["h"], bar["l"])
        if bar["h"] < max(bar["o"], bar["c"]) - tol:
            raise ContractError(
                f"candle row {i} high {bar['h']} below open/close "
                f"({bar['o']}/{bar['c']})")
        if bar["l"] > min(bar["o"], bar["c"]) + tol:
            raise ContractError(
                f"candle row {i} low {bar['l']} above open/close "
                f"({bar['o']}/{bar['c']})")
        candles.append(bar)

    warnings = []
    inversions = sum(1 for a, b in zip(candles, candles[1:])
                     if b["t"] < a["t"])
    if inversions:
        warnings.append(
            f"upstream rows out of order ({inversions} inversion(s)); "
            "sorted before analysis")
    candles.sort(key=lambda x: x["t"])

    seen = set()
    for bar in candles:
        if bar["t"] in seen:
            raise ContractError(
                f"duplicate candle timestamp {bar['t']} "
                "(which copy is true is unknowable)")
        seen.add(bar["t"])

    misaligned = sum(1 for bar in candles if bar["t"] % step)
    if misaligned:
        warnings.append(
            f"{misaligned} bar(s) not aligned to the {interval} "
            "bucket boundary")

    missing_bars = 0
    irregular = 0
    for a, b in zip(candles, candles[1:]):
        diff = b["t"] - a["t"]
        if diff > step:
            if diff % step == 0:
                missing_bars += diff // step - 1
            else:
                irregular += 1
    if missing_bars:
        warnings.append(
            f"{missing_bars} missing {interval} bar(s) inside the "
            "series (indicator periods span the gap)")
    if irregular:
        warnings.append(
            f"{irregular} irregularly spaced bar gap(s) "
            f"(not a multiple of {interval})")

    if now_ms is not None:
        if candles[-1]["t"] > now_ms + FUTURE_SKEW_MS:
            raise ContractError(
                f"last candle starts in the future "
                f"({candles[-1]['t']} > now {now_ms})")
        age = now_ms - candles[-1]["t"]
        if age > 2 * step:
            warnings.append(
                f"stale series: last {interval} bar started "
                f"{age / 3_600_000:.1f}h ago")
    return candles, warnings


def parse_hl_ctx(payload):
    """Validate one ``metaAndAssetCtxs`` reply -> per-asset context.

    The reply is ``[meta, ctxs]`` where ``ctxs[i]`` describes
    ``meta["universe"][i]``. The old code ``zip``-ed the halves, so a
    length mismatch silently dropped assets; here it is a contract
    violation, as are duplicate names and non-finite fields.
    """
    if not isinstance(payload, list) or len(payload) != 2:
        raise ContractError(
            "metaAndAssetCtxs payload must be a [meta, ctxs] pair")
    meta, ctxs = payload
    if not isinstance(meta, dict) or not isinstance(
            meta.get("universe"), list):
        raise ContractError("meta.universe must be a list")
    if not isinstance(ctxs, list):
        raise ContractError("asset contexts must be a list")
    universe = meta["universe"]
    if len(universe) != len(ctxs):
        raise ContractError(
            f"metaAndAssetCtxs length mismatch: {len(universe)} "
            f"universe entries vs {len(ctxs)} contexts "
            "(refusing to zip-truncate)")
    out = {}
    for i, (m, c) in enumerate(zip(universe, ctxs)):
        if not isinstance(m, dict) or not isinstance(c, dict):
            raise ContractError(f"asset {i} meta/context must be objects")
        name = m.get("name")
        if not isinstance(name, str) or not name:
            raise ContractError(f"asset {i} has no usable name")
        if name in out:
            raise ContractError(f"duplicate asset name {name!r}")
        missing = [k for k in CTX_FIELDS if k not in c]
        if missing:
            raise ContractError(
                f"asset {name} context missing keys: "
                f"{', '.join(missing)}")
        vals = {k: _number(c[k], f"asset {name} '{k}'")
                for k in CTX_FIELDS}
        if vals["markPx"] <= 0 or vals["prevDayPx"] <= 0:
            raise ContractError(f"asset {name} has non-positive price")
        if vals["openInterest"] < 0 or vals["dayNtlVlm"] < 0:
            raise ContractError(
                f"asset {name} has negative OI/volume")
        out[name] = {
            "funding_h": vals["funding"],        # per hour, decimal
            "oi": vals["openInterest"],           # coin units
            "day_ntl_vlm": vals["dayNtlVlm"],     # USD, 24h
            "mark": vals["markPx"],
            "prev_day_px": vals["prevDayPx"],
            "max_lev": m.get("maxLeverage"),
        }
    return out


def coverage_summary(effective, scannable, analyzed, degraded):
    """How much of the universe this run actually saw.

    ``scannable`` is the subset that *should* be analysable (a
    Hyperliquid perp exists); coverage is measured against it, not
    against the whole effective universe — coins without a perp are a
    known limitation, not a data failure. Verdict: ``complete``
    (>=95% of scannable analysed and no degraded series),
    ``degraded`` (>=80%, or any degraded series), ``poor`` (<80%),
    ``empty`` (nothing scannable). A run that saw half its universe
    must say so in the report, not just in a console line.
    """
    for name, value in (("effective", effective),
                        ("scannable", scannable),
                        ("analyzed", analyzed),
                        ("degraded", degraded)):
        if isinstance(value, bool) or not isinstance(value, int) \
                or value < 0:
            raise ValueError(f"{name} must be a non-negative int")
    if not analyzed <= scannable <= effective:
        raise ValueError(
            "need analyzed <= scannable <= effective, got "
            f"{analyzed}/{scannable}/{effective}")
    if degraded > analyzed:
        raise ValueError("degraded cannot exceed analyzed")
    pct = round(100.0 * analyzed / scannable, 1) if scannable else None
    if not scannable:
        verdict = "empty"
    elif pct >= 95 and degraded == 0:
        verdict = "complete"
    elif pct >= 80:
        verdict = "degraded"
    else:
        verdict = "poor"
    return {
        "effective": effective,
        "scannable": scannable,
        "analyzed": analyzed,
        "not_analyzed": effective - analyzed,
        "coverage_pct_of_scannable": pct,
        "degraded_series": degraded,
        "verdict": verdict,
    }
