"""Signal persistence across retained snapshots.

A single scan says what the indicators align on *now*; the retained
snapshots (see :mod:`.snapshot`) say whether that alignment is a
stable state or a coin flipping between directions every run. A LONG
that has printed five runs in a row and a LONG that reversed from
SHORT last run carry the same score in today's report and very
different weight — this module makes that difference explicit instead
of leaving it in a directory of JSON files nobody reads.

Definitions (stated, not implied):

- A symbol's *streak* counts consecutive **latest** runs, ending at
  the most recent snapshot, in which it was present with the same
  direction as its latest observation. Absence from a run breaks the
  streak: a symbol that vanished and came back did not persist.
- *Direction changes* count transitions between consecutive
  observations of the symbol (absent runs are skipped for this count
  but reported as gaps). A *reversal* is a LONG<->SHORT transition;
  moves through WAIT are changes, not reversals.
- Verdicts, in priority order: ``dropped`` (absent from the latest
  run), ``new`` (first seen in the latest run), ``flapping``
  (>= 3 direction changes or >= 2 reversals across the window),
  ``persistent_action`` (LONG/SHORT streak >= 3),
  ``stable_wait`` (WAIT streak >= 3), ``emerging`` (action streak
  1-2), ``unsettled_wait`` (anything else).

Loading is fail-closed like the rest of the scanner: one corrupt
snapshot aborts the history with the file named, because silently
dropping a run would fabricate streaks. At least two snapshots are
required — persistence over a single run is not a thing.
"""

import json

from .snapshot import SnapshotError, canonical, list_snapshots, \
    load_snapshot_file

FLAPPING_MIN_CHANGES = 3
FLAPPING_MIN_REVERSALS = 2
PERSISTENT_MIN_STREAK = 3
VERDICTS = ("persistent_action", "emerging", "flapping", "stable_wait",
            "unsettled_wait", "new", "dropped")


class HistoryError(ValueError):
    """History cannot be computed from the given snapshots."""


def load_history(directory):
    """All retained snapshots in ``directory``, chronological.

    Returns a list of canonical snapshot dicts. Raises
    :class:`HistoryError` when fewer than two snapshots exist;
    a corrupt snapshot raises :class:`SnapshotError` naming the
    file (never skipped)."""
    paths = list_snapshots(directory)
    if len(paths) < 2:
        raise HistoryError(
            f"{directory}: need at least 2 retained snapshots for "
            f"persistence analysis, found {len(paths)}")
    return [load_snapshot_file(p) for p in paths]


def _symbol_history(symbol, snaps):
    total = len(snaps)
    observations = []  # (run_index, signal) where present, in order
    for i, snap in enumerate(snaps):
        sig = snap["signals"].get(symbol)
        if sig is not None:
            observations.append((i, sig))
    first_idx, last_idx = observations[0][0], observations[-1][0]
    latest = observations[-1][1]
    present_in_latest = last_idx == total - 1

    # Streak: walk back from the latest run; absence or a direction
    # change ends it.
    streak = 0
    if present_in_latest:
        for i in range(total - 1, -1, -1):
            sig = snaps[i]["signals"].get(symbol)
            if sig is None or sig["direction"] != latest["direction"]:
                break
            streak += 1

    changes = reversals = 0
    for (_, prev), (_, cur) in zip(observations, observations[1:]):
        if prev["direction"] != cur["direction"]:
            changes += 1
            if {prev["direction"], cur["direction"]} == {"LONG", "SHORT"}:
                reversals += 1

    scores = [sig["score"] for _, sig in observations]
    if not present_in_latest:
        verdict = "dropped"
    elif first_idx == total - 1:
        verdict = "new"
    elif changes >= FLAPPING_MIN_CHANGES or \
            reversals >= FLAPPING_MIN_REVERSALS:
        verdict = "flapping"
    elif latest["direction"] in ("LONG", "SHORT") and \
            streak >= PERSISTENT_MIN_STREAK:
        verdict = "persistent_action"
    elif latest["direction"] == "WAIT" and \
            streak >= PERSISTENT_MIN_STREAK:
        verdict = "stable_wait"
    elif latest["direction"] in ("LONG", "SHORT"):
        verdict = "emerging"
    else:
        verdict = "unsettled_wait"

    return {
        "symbol": symbol,
        "verdict": verdict,
        "current_direction": latest["direction"],
        "current_score": latest["score"],
        "current_confidence": latest["confidence"],
        "present_in_latest": present_in_latest,
        "streak": streak,
        "runs_present": len(observations),
        "runs_total": total,
        "gap_runs": (last_idx - first_idx + 1) - len(observations),
        "first_seen_run": first_idx + 1,
        "last_seen_run": last_idx + 1,
        "direction_changes": changes,
        "reversals": reversals,
        "action_runs": sum(1 for _, s in observations
                           if s["direction"] in ("LONG", "SHORT")),
        "score_first": scores[0],
        "score_last": scores[-1],
        "score_min": min(scores),
        "score_max": max(scores),
        "trajectory": [[i + 1, s["direction"], s["score"]]
                       for i, s in observations],
    }


def analyze_history(snaps):
    """Persistence report over canonical snapshots (oldest first).

    Pure: inputs are re-canonicalised (malformed input raises
    :class:`SnapshotError`) and never mutated. Symbols are ordered
    by verdict priority, then streak descending, then symbol, so
    persistent actions surface first and flapping coins are named
    before the stable-WAIT tail."""
    if not isinstance(snaps, (list, tuple)) or len(snaps) < 2:
        raise HistoryError(
            "persistence analysis needs at least 2 snapshots, got "
            f"{len(snaps) if isinstance(snaps, (list, tuple)) else 'non-list'}")
    snaps = [canonical(s, where=f"snapshot[{i}]")
             for i, s in enumerate(snaps)]
    symbols = sorted({sym for s in snaps for sym in s["signals"]})
    rows = [_symbol_history(sym, snaps) for sym in symbols]
    order = {v: i for i, v in enumerate(VERDICTS)}
    rows.sort(key=lambda r: (order[r["verdict"]], -r["streak"],
                             r["symbol"]))
    verdict_counts = {v: sum(1 for r in rows if r["verdict"] == v)
                      for v in VERDICTS}
    return {
        "runs": len(snaps),
        "first_generated_utc": snaps[0].get("generated_utc"),
        "last_generated_utc": snaps[-1].get("generated_utc"),
        "symbols_tracked": len(rows),
        "verdict_counts": verdict_counts,
        "persistent_actions": [r["symbol"] for r in rows
                               if r["verdict"] == "persistent_action"],
        "flapping": [r["symbol"] for r in rows
                     if r["verdict"] == "flapping"],
        "symbols": rows,
    }


def render_text(report):
    lines = [
        f"Signal persistence over {report['runs']} retained runs "
        f"({report['first_generated_utc'] or 'unknown time'} -> "
        f"{report['last_generated_utc'] or 'unknown time'}), "
        f"{report['symbols_tracked']} symbols tracked.",
        "Verdicts: " + ", ".join(
            f"{v}={n}" for v, n in report["verdict_counts"].items()
            if n),
        "",
    ]
    for r in report["symbols"]:
        traj = " ".join(f"{d[0]}{s}" for _, d, s in r["trajectory"])
        lines.append(
            f"{r['symbol']:<10} {r['verdict']:<18} "
            f"{r['current_direction']} score {r['current_score']} "
            f"streak {r['streak']} present {r['runs_present']}/"
            f"{r['runs_total']} changes {r['direction_changes']} "
            f"reversals {r['reversals']}  [{traj}]")
    lines.append("")
    lines.append(
        "Streak = consecutive latest runs present with the same "
        "direction (absence breaks it). Persistent != profitable: "
        "this measures signal stability, not win probability.")
    return "\n".join(lines)


def render_json(report):
    return json.dumps(report, indent=1, sort_keys=True)
