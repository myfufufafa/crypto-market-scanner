"""Offline tests for signal persistence (history.py)."""

import copy
import json
import os
import tempfile
import unittest

from crypto_market_scanner.cli import main
from crypto_market_scanner.history import (HistoryError, analyze_history,
                                           load_history, render_json,
                                           render_text)
from crypto_market_scanner.snapshot import SnapshotError, write_snapshot
from datetime import datetime, timezone


def snap(day, signals):
    """signals: {symbol: (direction, score)}"""
    return {
        "generated_utc": f"2026-12-{day:02d} 02:00:00 UTC",
        "scanner_version": "0.7.0",
        "regime": None,
        "btc_gate": None,
        "signals": [
            {"symbol": sym, "direction": d, "score": s,
             "confidence": "MEDIUM" if d != "WAIT" else None,
             "rank": 1}
            for sym, (d, s) in signals.items()],
    }


def row(report, symbol):
    return next(r for r in report["symbols"] if r["symbol"] == symbol)


class AnalyzeHistoryTests(unittest.TestCase):
    def test_persistent_action_streak(self):
        snaps = [snap(d, {"BTC": ("LONG", 6)}) for d in (26, 27, 28, 29)]
        r = row(analyze_history(snaps), "BTC")
        self.assertEqual(r["verdict"], "persistent_action")
        self.assertEqual(r["streak"], 4)
        self.assertEqual(r["direction_changes"], 0)

    def test_flapping_by_changes_and_reversals(self):
        snaps = [snap(26, {"ETH": ("LONG", 5)}),
                 snap(27, {"ETH": ("SHORT", 5)}),
                 snap(28, {"ETH": ("LONG", 6)}),
                 snap(29, {"ETH": ("SHORT", 5)})]
        r = row(analyze_history(snaps), "ETH")
        self.assertEqual(r["verdict"], "flapping")
        self.assertEqual(r["reversals"], 3)
        self.assertEqual(r["streak"], 1)

    def test_flapping_beats_short_streak_but_not_long(self):
        # 3 changes early, then 3 stable LONG: still flapping by the
        # stated rule — the window's instability is named, not hidden.
        snaps = [snap(24, {"SOL": ("LONG", 5)}),
                 snap(25, {"SOL": ("WAIT", 2)}),
                 snap(26, {"SOL": ("SHORT", 5)}),
                 snap(27, {"SOL": ("LONG", 6)}),
                 snap(28, {"SOL": ("LONG", 6)}),
                 snap(29, {"SOL": ("LONG", 7)})]
        r = row(analyze_history(snaps), "SOL")
        self.assertEqual(r["verdict"], "flapping")
        self.assertEqual(r["streak"], 3)

    def test_absence_breaks_streak_and_counts_gap(self):
        snaps = [snap(26, {"ADA": ("LONG", 6)}),
                 snap(27, {}),
                 snap(28, {"ADA": ("LONG", 6)}),
                 snap(29, {"ADA": ("LONG", 6)})]
        r = row(analyze_history(snaps), "ADA")
        self.assertEqual(r["streak"], 2)
        self.assertEqual(r["gap_runs"], 1)
        self.assertEqual(r["verdict"], "emerging")
        self.assertEqual(r["direction_changes"], 0)

    def test_dropped_and_new(self):
        snaps = [snap(28, {"OLD": ("LONG", 6), "BTC": ("WAIT", 1)}),
                 snap(29, {"NEW": ("LONG", 5), "BTC": ("WAIT", 1)})]
        report = analyze_history(snaps)
        self.assertEqual(row(report, "OLD")["verdict"], "dropped")
        self.assertFalse(row(report, "OLD")["present_in_latest"])
        self.assertEqual(row(report, "OLD")["streak"], 0)
        self.assertEqual(row(report, "NEW")["verdict"], "new")

    def test_stable_and_unsettled_wait(self):
        snaps = [snap(d, {"XRP": ("WAIT", 1), "DOGE": ("LONG", 5)
                          if d == 26 else ("WAIT", 2)})
                 for d in (26, 27, 28)]
        report = analyze_history(snaps)
        self.assertEqual(row(report, "XRP")["verdict"], "stable_wait")
        self.assertEqual(row(report, "DOGE")["verdict"], "unsettled_wait")

    def test_score_range_and_trajectory(self):
        snaps = [snap(28, {"BTC": ("LONG", 4)}),
                 snap(29, {"BTC": ("LONG", 7)})]
        r = row(analyze_history(snaps), "BTC")
        self.assertEqual((r["score_first"], r["score_last"],
                          r["score_min"], r["score_max"]), (4, 7, 4, 7))
        self.assertEqual(r["trajectory"],
                         [[1, "LONG", 4], [2, "LONG", 7]])

    def test_ordering_persistent_first(self):
        snaps = [snap(d, {"ZZZ": ("WAIT", 1), "AAA": ("LONG", 6)})
                 for d in (27, 28, 29)]
        report = analyze_history(snaps)
        self.assertEqual(report["symbols"][0]["symbol"], "AAA")
        self.assertEqual(report["persistent_actions"], ["AAA"])
        self.assertEqual(report["verdict_counts"]["stable_wait"], 1)

    def test_requires_two_snapshots(self):
        with self.assertRaises(HistoryError):
            analyze_history([snap(29, {})])
        with self.assertRaises(HistoryError):
            analyze_history("nope")

    def test_malformed_snapshot_rejected(self):
        bad = snap(29, {"BTC": ("LONG", 99)})
        with self.assertRaises(SnapshotError):
            analyze_history([snap(28, {}), bad])

    def test_input_not_mutated(self):
        snaps = [snap(28, {"BTC": ("LONG", 6)}),
                 snap(29, {"BTC": ("LONG", 6)})]
        before = copy.deepcopy(snaps)
        analyze_history(snaps)
        self.assertEqual(snaps, before)

    def test_render_text_and_json(self):
        snaps = [snap(d, {"BTC": ("LONG", 6)}) for d in (28, 29)]
        report = analyze_history(snaps)
        text = render_text(report)
        self.assertIn("BTC", text)
        self.assertIn("Persistent != profitable", text)
        self.assertEqual(json.loads(render_json(report))["runs"], 2)


class LoadHistoryTests(unittest.TestCase):
    def _write(self, directory, day, signals):
        from crypto_market_scanner.snapshot import canonical
        now = datetime(2026, 12, day, 2, 0, tzinfo=timezone.utc)
        return write_snapshot(directory, canonical(snap(day, signals)),
                              now)

    def test_loads_chronological(self):
        with tempfile.TemporaryDirectory() as d:
            self._write(d, 29, {"BTC": ("LONG", 7)})
            self._write(d, 28, {"BTC": ("LONG", 6)})
            snaps = load_history(d)
            self.assertEqual([s["signals"]["BTC"]["score"]
                              for s in snaps], [6, 7])

    def test_too_few_snapshots(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(HistoryError):
                load_history(d)
            self._write(d, 29, {})
            with self.assertRaises(HistoryError):
                load_history(d)

    def test_corrupt_snapshot_named_not_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            self._write(d, 28, {"BTC": ("LONG", 6)})
            bad = os.path.join(
                d, "signal-snapshot-20261229-020000.json")
            with open(bad, "w") as fh:
                fh.write("{not json")
            with self.assertRaises(SnapshotError) as ctx:
                load_history(d)
            self.assertIn("20261229", str(ctx.exception))


class CliHistoryTests(unittest.TestCase):
    def test_cli_history_and_conflicts(self):
        with tempfile.TemporaryDirectory() as d:
            from crypto_market_scanner.snapshot import canonical
            for day in (28, 29):
                now = datetime(2026, 12, day, 2, 0,
                               tzinfo=timezone.utc)
                write_snapshot(
                    d, canonical(snap(day, {"BTC": ("LONG", 6)})), now)
            out = os.path.join(d, "history.txt")
            self.assertEqual(
                main(["--history", d, "--history-out", out]), 0)
            with open(out) as fh:
                self.assertIn("BTC", fh.read())
            self.assertEqual(
                main(["--history", d, "--compare", "a", "b"]), 2)
            self.assertEqual(
                main(["--history", d, "--dry-run"]), 2)
            self.assertEqual(
                main(["--history", os.path.join(d, "missing")]), 1)


if __name__ == "__main__":
    unittest.main()
