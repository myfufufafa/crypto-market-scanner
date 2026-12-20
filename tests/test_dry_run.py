"""Offline tests for --dry-run preview mode (v0.5.0).

Pattern: preview-before-effect — a scan declares every file it would
write before writing any of them, and a dry run produces exactly that
plan plus the report, touching nothing on disk (so the next real run
still diffs against the same snapshot and OI baseline).
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from crypto_market_scanner.cli import main, parse_args, persist_run, plan_writes
from crypto_market_scanner.snapshot import list_snapshots, previous_snapshot

NOW = datetime(2026, 12, 20, 2, 0, 0, tzinfo=timezone.utc)


def run_data():
    return {
        "generated_utc": "2026-12-20 02:00:00 UTC",
        "generated_local": "2026-12-20 02:00 UTC",
        "scanner_version": "0.5.0",
        "binance_reachability": {"spot_ping": "ok", "fapi_ping": "ok"},
        "universe_top": 10, "universe_n": 10, "universe_effective": 2,
        "analyzed": 2, "regime": None, "btc_gate": None,
        "counts": {"LONG": 0, "SHORT": 0, "WAIT": 2,
                   "LONG_WATCH": 0, "TOP_GAINERS": 0},
        "gainers_disabled": True,
        "signals": [
            {"symbol": "BTC", "direction": "WAIT", "score": 3,
             "confidence": None, "rank": 1, "reason": "no dominant side",
             "analysis": {"long_score": 3, "short_score": 3}},
            {"symbol": "ETH", "direction": "WAIT", "score": 2,
             "confidence": None, "rank": 2, "reason": "no dominant side",
             "analysis": {"long_score": 2, "short_score": 2}},
        ],
        "long_watch": [], "top_gainers": [], "no_candles": [],
        "skipped": [], "oi_prev": {}, "changes_since_previous": None,
        "dry_run": False,
    }


class PlanWritesTest(unittest.TestCase):
    def test_plan_names_every_effect(self):
        plan = plan_writes("output", NOW)
        self.assertEqual(plan["markdown"],
                         os.path.join("output", "signals-2026-12-20.md"))
        self.assertEqual(plan["json"],
                         os.path.join("output", "signals-2026-12-20.json"))
        self.assertEqual(plan["oi_snapshot"],
                         os.path.join("output", "oi_snapshot.json"))
        self.assertEqual(
            plan["snapshot"],
            os.path.join("output", "snapshots",
                         "signal-snapshot-20261220-020000.json"))

    def test_plan_is_pure_no_directory_created(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "output")
            plan_writes(out, NOW)
            self.assertFalse(os.path.exists(out))


class PersistRunTest(unittest.TestCase):
    def test_dry_run_writes_nothing_at_all(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "output")
            plan = persist_run(run_data(), out, NOW, {"BTC": 1.0},
                               dry_run=True)
            self.assertFalse(os.path.exists(out))
            self.assertEqual(plan, plan_writes(out, NOW))

    def test_dry_run_preserves_existing_baselines(self):
        # The point of a preview: previous snapshot + OI file must be
        # byte-identical afterwards, or the next real run diffs
        # against a baseline the operator never approved.
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "output")
            persist_run(run_data(), out, NOW, {"BTC": 1.0})
            before = {}
            for root, _dirs, files in os.walk(out):
                for name in files:
                    path = os.path.join(root, name)
                    with open(path, "rb") as fh:
                        before[path] = fh.read()
            later = datetime(2026, 12, 20, 3, 0, 0, tzinfo=timezone.utc)
            persist_run(run_data(), out, later, {"BTC": 2.0},
                        dry_run=True)
            after = {}
            for root, _dirs, files in os.walk(out):
                for name in files:
                    path = os.path.join(root, name)
                    with open(path, "rb") as fh:
                        after[path] = fh.read()
            self.assertEqual(before, after)
            self.assertEqual(len(list_snapshots(
                os.path.join(out, "snapshots"))), 1)

    def test_real_run_writes_all_four_files(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "output")
            plan = persist_run(run_data(), out, NOW, {"BTC": 1.0})
            for key in ("markdown", "json", "oi_snapshot", "snapshot"):
                self.assertTrue(os.path.isfile(plan[key]), key)
            with open(plan["json"], encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["dry_run"], False)
            prev = previous_snapshot(plan["snapshot_dir"])
            self.assertEqual(prev[0], plan["snapshot"])
            self.assertEqual(sorted(prev[1]["signals"]), ["BTC", "ETH"])

    def test_real_run_same_second_snapshot_suffixes(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "output")
            first = persist_run(run_data(), out, NOW, {})
            second = persist_run(run_data(), out, NOW, {})
            self.assertNotEqual(first["snapshot"], second["snapshot"])
            self.assertTrue(second["snapshot"].endswith("-2.json"))


class CliFlagTest(unittest.TestCase):
    def test_dry_run_flag_parses(self):
        self.assertTrue(parse_args(["--dry-run"]).dry_run)
        self.assertFalse(parse_args([]).dry_run)

    def test_dry_run_with_compare_rejected(self):
        self.assertEqual(
            main(["--dry-run", "--compare", "a.json", "b.json"]), 2)


if __name__ == "__main__":
    unittest.main()
