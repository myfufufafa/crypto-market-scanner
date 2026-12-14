"""Offline tests for run-to-run signal snapshots (v0.4.0)."""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from crypto_market_scanner.cli import main, parse_args, run_compare
from crypto_market_scanner.snapshot import (
    SnapshotError, canonical, compare, list_snapshots,
    load_snapshot_file, previous_snapshot, render_json,
    render_markdown, write_snapshot)


def run_data(signals, regime=None, gate=None, ts="2026-12-14 02:00:00 UTC"):
    return {"generated_utc": ts, "scanner_version": "0.4.0",
            "regime": regime, "btc_gate": gate, "signals": signals}


def sig(symbol, direction, score, confidence=None, rank=1):
    return {"symbol": symbol, "direction": direction, "score": score,
            "confidence": confidence, "rank": rank}


BEFORE = run_data(
    [sig("BTC", "SHORT", 4, "LOW", 1), sig("ETH", "WAIT", 3, None, 2),
     sig("SOL", "LONG", 6, "HIGH", 3), sig("OLD", "WAIT", 2, None, 4)],
    regime={"zone": "NEUTRAL", "score": 46})
AFTER = run_data(
    [sig("BTC", "LONG", 5, "MEDIUM", 1), sig("ETH", "LONG", 5, "MEDIUM", 2),
     sig("SOL", "WAIT", 3, None, 3), sig("NEW", "WAIT", 1, None, 4)],
    regime={"zone": "BULLISH", "score": 71}, gate="block_short",
    ts="2026-12-14 09:00:00 UTC")


class TestCanonical(unittest.TestCase):
    def test_counts_recomputed_not_trusted(self):
        data = run_data([sig("BTC", "LONG", 5, "MEDIUM")])
        data["counts"] = {"LONG": 99, "SHORT": 99, "WAIT": 99}
        snap = canonical(data)
        self.assertEqual(snap["counts"],
                         {"LONG": 1, "SHORT": 0, "WAIT": 0})

    def test_sorted_symbols_and_regime_trimmed(self):
        snap = canonical(BEFORE)
        self.assertEqual(list(snap["signals"]),
                         ["BTC", "ETH", "OLD", "SOL"])
        self.assertEqual(snap["regime"], {"zone": "NEUTRAL", "score": 46})

    def test_canonical_round_trip(self):
        snap = canonical(BEFORE)
        self.assertEqual(canonical(snap)["signals"], snap["signals"])

    def test_duplicate_symbol_rejected(self):
        with self.assertRaises(SnapshotError):
            canonical(run_data([sig("BTC", "LONG", 5),
                                sig("BTC", "WAIT", 1)]))

    def test_bad_fields_rejected(self):
        for bad in (sig("btc", "LONG", 5), sig("BTC", "UP", 5),
                    sig("BTC", "LONG", 8), sig("BTC", "LONG", True),
                    sig("BTC", "LONG", 5, "SURE"), sig("BTC", "LONG", 5, None, 0)):
            with self.assertRaises(SnapshotError, msg=str(bad)):
                canonical(run_data([bad]))

    def test_bad_regime_and_gate_rejected(self):
        with self.assertRaises(SnapshotError):
            canonical(run_data([], regime={"zone": 3, "score": 1}))
        with self.assertRaises(SnapshotError):
            canonical(run_data([], gate="block_everything"))

    def test_non_list_signals_rejected(self):
        with self.assertRaises(SnapshotError):
            canonical({"signals": "BTC"})


class TestCompare(unittest.TestCase):
    def setUp(self):
        self.diff = compare(canonical(BEFORE), canonical(AFTER))

    def test_direction_kinds(self):
        kinds = {f["symbol"]: f["kind"]
                 for f in self.diff["direction_changes"]}
        self.assertEqual(kinds, {"BTC": "reversal", "ETH": "new_action",
                                 "SOL": "dropped_action"})

    def test_added_removed(self):
        self.assertEqual(self.diff["added_symbols"], ["NEW"])
        self.assertEqual(self.diff["removed_symbols"], ["OLD"])

    def test_counts_delta_and_regime_gate(self):
        self.assertEqual(self.diff["counts_delta"],
                         {"LONG": 1, "SHORT": -1, "WAIT": 0})
        self.assertEqual(self.diff["regime_change"]["to"]["zone"],
                         "BULLISH")
        self.assertEqual(self.diff["gate_change"],
                         {"from": None, "to": "block_short"})

    def test_identical_runs_no_changes(self):
        diff = compare(canonical(BEFORE), canonical(BEFORE))
        self.assertEqual(diff["direction_changes"], [])
        self.assertEqual(diff["unchanged"], 4)
        self.assertIn("No signal changes", render_markdown(diff))

    def test_render_markdown_and_json(self):
        md = render_markdown(self.diff)
        self.assertIn("**BTC** REVERSED: SHORT (score 4) → LONG (score 5)",
                      md)
        self.assertIn("Entered universe: NEW", md)
        self.assertEqual(json.loads(render_json(self.diff))["unchanged"], 0)


class TestStore(unittest.TestCase):
    def test_append_only_same_second(self):
        now = datetime(2026, 12, 14, 2, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            p1 = write_snapshot(d, canonical(BEFORE), now)
            p2 = write_snapshot(d, canonical(AFTER), now)
            self.assertNotEqual(p1, p2)
            self.assertTrue(p2.endswith("-2.json"))
            self.assertEqual(len(list_snapshots(d)), 2)
            path, latest = previous_snapshot(d)
            self.assertEqual(path, p2)
            self.assertEqual(latest["counts"]["LONG"], 2)

    def test_missing_dir_is_empty_not_error(self):
        with tempfile.TemporaryDirectory() as d:
            missing = os.path.join(d, "nope")
            self.assertEqual(list_snapshots(missing), [])
            self.assertIsNone(previous_snapshot(missing))

    def test_corrupt_latest_fails_closed(self):
        now = datetime(2026, 12, 14, 2, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            write_snapshot(d, canonical(BEFORE), now)
            bad = os.path.join(d, "signal-snapshot-20261214-030000.json")
            with open(bad, "w") as fh:
                fh.write("{not json")
            with self.assertRaises(SnapshotError):
                previous_snapshot(d)
            with self.assertRaises(SnapshotError):
                load_snapshot_file(bad)

    def test_load_full_signals_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "signals.json")
            with open(path, "w") as fh:
                json.dump(BEFORE, fh)
            self.assertEqual(load_snapshot_file(path)["counts"]["SHORT"], 1)


class TestCompareCli(unittest.TestCase):
    def test_compare_offline_json_and_error(self):
        with tempfile.TemporaryDirectory() as d:
            a, b, out = (os.path.join(d, n)
                         for n in ("a.json", "b.json", "out.json"))
            for path, data in ((a, BEFORE), (b, AFTER)):
                with open(path, "w") as fh:
                    json.dump(data, fh)
            args = parse_args(["--compare", a, b,
                               "--compare-format", "json",
                               "--compare-out", out])
            self.assertEqual(run_compare(args), 0)
            with open(out) as fh:
                self.assertEqual(json.load(fh)["counts_delta"]["LONG"], 1)
            bad = parse_args(["--compare", a, os.path.join(d, "missing.json")])
            self.assertEqual(run_compare(bad), 1)
            self.assertEqual(main(["--compare", a, b]), 0)


if __name__ == "__main__":
    unittest.main()
