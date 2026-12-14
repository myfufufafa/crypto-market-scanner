"""Run-to-run signal snapshots: retain, then reflect.

Pattern adapted from the retain/reflect idea studied in
``hindsightai/hindsight`` (MIT) and first applied in the sibling
``web3-airdrop-tracker`` v0.4.0: every scan *retains* a compact,
append-only snapshot of its signals, and the next scan *reflects* on
what changed (new/dropped/reversed action signals, score and
confidence moves, BTC regime shift) instead of presenting each run as
if it were the first.

Snapshots are plain JSON on local disk. Loading is fail-closed: a
malformed file raises :class:`SnapshotError` rather than being
silently skipped or partially trusted, and counts are always
recomputed from the signal list, never read from the file.
"""

import json
import os
import re

SCHEMA = 1
DIRECTIONS = ("LONG", "SHORT", "WAIT")
CONFIDENCES = (None, "HIGH", "MEDIUM", "LOW")
_SYMBOL_RE = re.compile(r"^[A-Z0-9]{1,20}$")
_SNAPSHOT_RE = re.compile(r"^signal-snapshot-\d{8}-\d{6}(?:-\d+)?\.json$")


class SnapshotError(ValueError):
    """A snapshot / signals file failed validation."""


def _check_signal(raw, where):
    if not isinstance(raw, dict):
        raise SnapshotError(f"{where}: signal is not an object")
    symbol = raw.get("symbol")
    if not isinstance(symbol, str) or not _SYMBOL_RE.match(symbol):
        raise SnapshotError(f"{where}: bad symbol {symbol!r}")
    direction = raw.get("direction")
    if direction not in DIRECTIONS:
        raise SnapshotError(f"{where}: {symbol} bad direction {direction!r}")
    score = raw.get("score")
    if isinstance(score, bool) or not isinstance(score, int) \
            or not 0 <= score <= 7:
        raise SnapshotError(f"{where}: {symbol} bad score {score!r}")
    confidence = raw.get("confidence")
    if confidence not in CONFIDENCES:
        raise SnapshotError(
            f"{where}: {symbol} bad confidence {confidence!r}")
    rank = raw.get("rank")
    if rank is not None and (isinstance(rank, bool)
                             or not isinstance(rank, int) or rank < 1):
        raise SnapshotError(f"{where}: {symbol} bad rank {rank!r}")
    return symbol, {"direction": direction, "score": score,
                    "confidence": confidence, "rank": rank}


def canonical(data, where="run data"):
    """Reduce a full run dict (or a loaded signals JSON) to the compact
    canonical snapshot. Raises SnapshotError on any malformed signal;
    duplicate symbols are rejected, never merged."""
    if not isinstance(data, dict):
        raise SnapshotError(f"{where}: top level is not an object")
    raw_signals = data.get("signals")
    if isinstance(raw_signals, dict):  # already-canonical snapshot
        raw_signals = [{"symbol": sym, **sig}
                       for sym, sig in raw_signals.items()]
    if not isinstance(raw_signals, list):
        raise SnapshotError(f"{where}: 'signals' is not a list")
    signals = {}
    for i, raw in enumerate(raw_signals):
        symbol, sig = _check_signal(raw, f"{where} signals[{i}]")
        if symbol in signals:
            raise SnapshotError(f"{where}: duplicate symbol {symbol}")
        signals[symbol] = sig
    regime = data.get("regime")
    if regime is not None:
        if not isinstance(regime, dict) \
                or not isinstance(regime.get("zone"), str) \
                or isinstance(regime.get("score"), bool) \
                or not isinstance(regime.get("score"), (int, float)):
            raise SnapshotError(f"{where}: bad regime {regime!r}")
        regime = {"zone": regime["zone"], "score": regime["score"]}
    gate = data.get("btc_gate")
    if gate not in (None, "block_long", "block_short"):
        raise SnapshotError(f"{where}: bad btc_gate {gate!r}")
    counts = {d: sum(1 for s in signals.values() if s["direction"] == d)
              for d in DIRECTIONS}
    return {
        "schema": SCHEMA,
        "generated_utc": data.get("generated_utc"),
        "scanner_version": data.get("scanner_version"),
        "regime": regime,
        "btc_gate": gate,
        "counts": counts,
        "signals": dict(sorted(signals.items())),
    }


def load_snapshot_file(path):
    """Load a signals JSON or canonical snapshot file, fail-closed."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise SnapshotError(f"{path}: cannot load ({e})") from e
    return canonical(data, where=str(path))


def snapshot_filename(now):
    return now.strftime("signal-snapshot-%Y%m%d-%H%M%S.json")


def write_snapshot(directory, snap, now):
    """Append-only write: never overwrites an existing snapshot; a
    same-second rerun gets a ``-2``, ``-3`` … suffix. Returns the path."""
    os.makedirs(directory, exist_ok=True)
    base = snapshot_filename(now)
    stem = base[:-len(".json")]
    candidate, n = base, 1
    while True:
        path = os.path.join(directory, candidate)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            n += 1
            candidate = f"{stem}-{n}.json"
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(snap, fh, indent=1, sort_keys=True)
            fh.write("\n")
        return path


def list_snapshots(directory):
    """Snapshot paths in chronological (filename) order. A missing
    directory means no snapshots yet, not an error."""
    if not os.path.isdir(directory):
        return []

    def order(name):
        # Lexicographic sort is WRONG here: "...-020000-2.json" sorts
        # before "...-020000.json" ('-' < '.'). Order by timestamp,
        # then by same-second suffix (no suffix = first write).
        m = re.match(r"^signal-snapshot-(\d{8}-\d{6})(?:-(\d+))?\.json$",
                     name)
        return m.group(1), int(m.group(2) or 1)

    return [os.path.join(directory, name)
            for name in sorted((n for n in os.listdir(directory)
                                if _SNAPSHOT_RE.match(n)), key=order)]


def previous_snapshot(directory):
    """Latest retained snapshot as (path, canonical dict), or None.
    A corrupt latest snapshot raises — history is never silently
    skipped to an older, convenient one."""
    paths = list_snapshots(directory)
    if not paths:
        return None
    return paths[-1], load_snapshot_file(paths[-1])


def compare(before, after):
    """Diff two canonical snapshots. Pure function, stable ordering."""
    b, a = before["signals"], after["signals"]
    added = sorted(set(a) - set(b))
    removed = sorted(set(b) - set(a))
    flips, score_changes, confidence_changes = [], [], []
    unchanged = 0
    for sym in sorted(set(a) & set(b)):
        old, new = b[sym], a[sym]
        if old == new:
            unchanged += 1
            continue
        if old["direction"] != new["direction"]:
            if old["direction"] == "WAIT":
                kind = "new_action"
            elif new["direction"] == "WAIT":
                kind = "dropped_action"
            else:
                kind = "reversal"
            flips.append({"symbol": sym, "kind": kind,
                          "from": old["direction"], "to": new["direction"],
                          "score_from": old["score"],
                          "score_to": new["score"]})
        if old["score"] != new["score"]:
            score_changes.append({"symbol": sym, "from": old["score"],
                                  "to": new["score"],
                                  "direction": new["direction"]})
        if old["confidence"] != new["confidence"]:
            confidence_changes.append({"symbol": sym,
                                       "from": old["confidence"],
                                       "to": new["confidence"]})
    regime_change = None
    if before.get("regime") != after.get("regime"):
        regime_change = {"from": before.get("regime"),
                         "to": after.get("regime")}
    return {
        "before_generated_utc": before.get("generated_utc"),
        "after_generated_utc": after.get("generated_utc"),
        "counts_before": before["counts"],
        "counts_after": after["counts"],
        "counts_delta": {d: after["counts"][d] - before["counts"][d]
                         for d in DIRECTIONS},
        "regime_change": regime_change,
        "gate_change": ({"from": before.get("btc_gate"),
                         "to": after.get("btc_gate")}
                        if before.get("btc_gate") != after.get("btc_gate")
                        else None),
        "added_symbols": added,
        "removed_symbols": removed,
        "direction_changes": flips,
        "score_changes": score_changes,
        "confidence_changes": confidence_changes,
        "unchanged": unchanged,
    }


def _regime_text(regime):
    return "UNKNOWN" if not regime else f"{regime['zone']} {regime['score']}/100"


def render_markdown(diff):
    lines = ["## Changes since previous run\n"]
    lines.append(
        f"Previous run: {diff['before_generated_utc'] or 'unknown time'} → "
        f"this run: {diff['after_generated_utc'] or 'unknown time'}. "
        f"Counts LONG {diff['counts_before']['LONG']}→"
        f"{diff['counts_after']['LONG']}, SHORT "
        f"{diff['counts_before']['SHORT']}→{diff['counts_after']['SHORT']}, "
        f"WAIT {diff['counts_before']['WAIT']}→"
        f"{diff['counts_after']['WAIT']}; {diff['unchanged']} signal(s) "
        "unchanged.\n")
    if diff["regime_change"]:
        lines.append(f"- BTC regime: "
                     f"{_regime_text(diff['regime_change']['from'])} → "
                     f"{_regime_text(diff['regime_change']['to'])}")
    if diff["gate_change"]:
        lines.append(f"- BTC gate: {diff['gate_change']['from']} → "
                     f"{diff['gate_change']['to']}")
    labels = {"new_action": "new action signal",
              "dropped_action": "dropped to WAIT",
              "reversal": "REVERSED"}
    for f in diff["direction_changes"]:
        lines.append(f"- **{f['symbol']}** {labels[f['kind']]}: "
                     f"{f['from']} (score {f['score_from']}) → "
                     f"{f['to']} (score {f['score_to']})")
    for s in diff["score_changes"]:
        if not any(f["symbol"] == s["symbol"]
                   for f in diff["direction_changes"]):
            lines.append(f"- {s['symbol']} ({s['direction']}) score "
                         f"{s['from']} → {s['to']}")
    for c in diff["confidence_changes"]:
        lines.append(f"- {c['symbol']} confidence "
                     f"{c['from'] or '—'} → {c['to'] or '—'}")
    if diff["added_symbols"]:
        lines.append("- Entered universe: "
                     + ", ".join(diff["added_symbols"]))
    if diff["removed_symbols"]:
        lines.append("- Left universe: "
                     + ", ".join(diff["removed_symbols"]))
    if not any((diff["regime_change"], diff["gate_change"],
                diff["direction_changes"], diff["score_changes"],
                diff["confidence_changes"], diff["added_symbols"],
                diff["removed_symbols"])):
        lines.append("- No signal changes since the previous run.")
    lines.append("")
    return "\n".join(lines)


def render_json(diff):
    return json.dumps(diff, indent=1, sort_keys=True)
