# crypto-market-scanner

Scan the top crypto coins for LONG/SHORT entry signals — **analysis only**.
This tool never places orders, never holds keys, and never needs an account.

It screens the top-N coins by market cap, keeps the ones listed on Binance
spot, analyses 4H candles (primary) with 1H confirmation, and writes a
Markdown report + a machine-readable JSON file.

- **Direction score 0–7 per side** — EMA trend stack, RSI window, MACD
  histogram, volume confirmation, extreme-funding contrarian edge, 1H
  confirmation.
- **BTC regime proxy + gate** — weak counter-trend alt signals (score < 6)
  are blocked while BTC trends strongly the other way; strong setups
  (score ≥ 6) pass through, flagged as against-the-gate.
- **ATR-based levels** — risk = 1.5 ATR, TP1 = +2R, TP2 = +3R; coins too
  extended from EMA20 (> 2 ATR) are WAIT, not chased.
- **Long watchlist** — coins leaning long but not entry-ready yet.
- **Top gainers** — coins up ≥ 5% in 24h from the CoinGecko top-1000
  (watchlist, not entry signals).
- **Run-to-run changes** — every scan retains a compact, append-only
  signal snapshot; the next report opens with what changed (new /
  dropped / reversed action signals, score & confidence moves, BTC
  regime shift) instead of presenting each run as the first.
- **Signal persistence** — `--history` reads every retained snapshot
  and separates a LONG that has printed five runs in a row from one
  that reversed out of SHORT last run: streaks (absence breaks them),
  direction changes, LONG↔SHORT reversals, and a named verdict per
  symbol (persistent_action / emerging / flapping / stable_wait /
  unsettled_wait / new / dropped). Stability, not win probability.
- **Honest unknowns** — when a value cannot be computed it is reported as
  UNKNOWN, never guessed.
- **Upstream contract validation + coverage verdict** — every
  Hyperliquid payload is checked against an explicit contract before
  indicators trust it; violations skip the coin with the reason
  recorded, data-quality warnings (gaps, stale/out-of-order bars)
  travel with the signal, and each report states how much of the
  scannable universe the run actually saw
  (complete / degraded / poor).

## Data sources (all public, no API key)

| Need | Source |
| --- | --- |
| Market-cap ranking | CoinGecko `/coins/markets` |
| Binance spot listing check | CoinGecko `/exchanges/binance/tickers` |
| Candles (4H/1H), funding, OI, volume | Hyperliquid `info` endpoint |

The Binance REST API is geo-blocked from some networks/regions
(HTTP 451) — the scanner probes it once per run and records the result,
then uses Hyperliquid candles as the price feed (Hyperliquid prices
broadly track Binance). Binance funding is UNKNOWN when the API is
unreachable; Hyperliquid funding is used instead.

## Install & run

Requires Python 3.10+ and `curl` (used for large Hyperliquid responses).
Standard library only — no pip dependencies.

```bash
git clone https://github.com/myfufufafa/crypto-market-scanner.git
cd crypto-market-scanner
python -m crypto_market_scanner --universe 250 --out output
```

Options:

```
--universe N     top-N coins by market cap to scan (default 250)
--out DIR        output directory for report + JSON (default ./output)
--no-gainers     skip the top-1000 gainer pool
--min-score N    minimum direction score for an action signal (default 5;
                 one point below still yields a LOW-confidence signal)
--compare A B    offline: diff two signals/snapshot JSON files and exit
                 (no network); --compare-format markdown|json,
                 --compare-out FILE
--history DIR    offline: persistence report over retained snapshots
                 in DIR (streaks/flapping/persistent actions);
                 --history-format text|json, --history-out FILE
--dry-run        preview only: full scan + report printed to stdout +
                 the exact files that WOULD be written, but nothing
                 is written (output directory not even created)
```

Each scan also writes `output/snapshots/signal-snapshot-YYYYMMDD-HHMMSS.json`
(append-only — a same-second rerun gets a `-2` suffix, history is never
overwritten) and, when a previous snapshot exists, a "Changes since
previous run" section in the report. Example diff (sample run vs a
labelled fictional second run):
[`examples/signal-compare-sample.md`](examples/signal-compare-sample.md).

Output per run: `output/signals-YYYY-MM-DD.md` and
`output/signals-YYYY-MM-DD.json`, plus `output/oi_snapshot.json` (open
interest snapshot, used to compute OI change on the next run). A real
sample report from a top-10 smoke run is in
[`examples/signals-sample.md`](examples/signals-sample.md).

## Interpreting the output

- **LONG / SHORT (HIGH/MEDIUM/LOW)** — an action signal. Confidence
  measures *indicator alignment*, not win probability. Always verify
  price and levels before acting.
- **WAIT** — no dominant direction, blocked by the BTC gate, too extended,
  or ATR unknown. The reason is printed.
- **Long watchlist** — not entry signals. Enter only if the score later
  reaches ≥ 5 with a full setup.
- **Top gainers** — not entry signals. Do not chase price; enter only on
  a pullback + full setup. RSI4 ≥ 70 = hot/overbought.

## Method (summary)

```
LONG/SHORT score (0-7 per side):
  L1  EMA trend stack 4H .......... 0-2
  L2  RSI 4H in window ............ 0-1
  L3  MACD histogram sign ......... 0-1
  L4  Volume above 20-bar average . 0-1
  L5  Extreme funding (contrarian)  0-1
  L6  1H confirmation ............. 0-1

Action signal: score >= 5 and strictly above the other side.
Score 4 with a lead: LOW-confidence signal.
BTC gate: weak counter-trend (score < 6) blocked; >= 6 passes, flagged.
Levels: risk 1.5 ATR; TP1 +2R; TP2 +3R. Extended > 2 ATR from EMA20: WAIT.
```

## Design notes

- **Data is data.** Everything fetched from CoinGecko/Hyperliquid is
  parsed as JSON and only ever read as numbers and strings. Nothing
  fetched is executed, rendered as code, or passed to a shell — market
  data can contain arbitrary text, and this scanner treats it as
  untrusted input.
- **No look-ahead.** Every indicator is computed from candles at or
  before the bar it describes; the last (still-forming) bar is excluded
  from volume comparison.
- **Neutral funding scores zero.** Funding only counts when extreme
  (contrarian edge); neutral funding adds nothing to either side.
- **Negative results are results.** A run with zero action signals is a
  valid outcome, reported as such — the scanner does not lower its bar
  to manufacture signals.
- **Persistent findings, not one-shot reports (v0.7.0, pattern from
  `BitterSecurity/Decepticon`, Apache-2.0 — findings persist in a
  knowledge graph across the whole engagement instead of dying in a
  one-shot report; design studied via README, no code adopted, and
  nothing offensive is run here).** The retained snapshots are this
  scanner's findings store; `history.py` reads the whole window:
  streak counts consecutive latest runs present with the same
  direction (absence breaks it — a symbol that vanished and came
  back did not persist), reversals count LONG↔SHORT transitions
  only (moves through WAIT are changes, not reversals), and
  `flapping` (>= 3 changes or >= 2 reversals) is named even when
  the latest streak looks calm, because the window's instability is
  the finding. One corrupt snapshot aborts the report with the file
  named — silently dropping a run would fabricate streaks. Example:
  [`examples/history-sample.txt`](examples/history-sample.txt).
- **Payload contracts (v0.6.0, pattern from
  `kalil0321/reverse-api-engineer`, MIT — a typed client derived from
  the traffic a site actually sends, saved config re-validated before
  a session, an offline `doctor` preflight that refuses unsupported
  setups).** `contract.py` states the Hyperliquid payload shape
  explicitly and checks it on every fetch. Contract violations raise
  and skip the coin with the reason recorded: non-list payloads,
  missing keys, booleans/non-finite/non-positive prices, negative
  volume, self-contradicting OHLC, duplicate timestamps, future
  bars, and a `metaAndAssetCtxs` reply whose halves differ in length
  (the old code `zip`-truncated that silently). Usable-but-degraded
  series return warnings instead — missing bars, irregular spacing,
  out-of-order rows, misaligned buckets, a stale last bar — which
  travel with the coin's signal and cap the run's coverage verdict
  (`coverage_summary`: analysed vs *scannable* coins, complete
  ≥95% with no degraded series, degraded ≥80%, poor below that), so
  a run that saw half its universe says so in the report instead of
  presenting missing signals as absent ones. Example:
  [`examples/data-quality-sample.txt`](examples/data-quality-sample.txt).
- **Preview-before-effect (v0.5.0, pattern from
  `walidboulanouar/freefall`, MIT — dry-run mode that plans on the
  real screen without clicking, live mode only on explicit request).**
  Every scan computes its full write plan (`plan_writes`: report,
  JSON, OI snapshot, signal snapshot) before any file is touched and
  prints it up front under `--dry-run`; `persist_run` is the single
  write path, and with `dry_run=True` it returns the plan and writes
  nothing — no directory creation, no snapshot, no OI update. That
  last part is the point: a preview must not move the baselines the
  next real run diffs against. Tests assert byte-identical
  preservation of an existing output tree across a dry run.
  Example: [`examples/dry-run-sample.txt`](examples/dry-run-sample.txt).
- **Retain/reflect snapshots (v0.4.0, pattern from
  `hindsightai/hindsight`, MIT, via `web3-airdrop-tracker` v0.4.0).**
  `snapshot.py`: canonical per-symbol record (direction/score/
  confidence/rank), counts always recomputed from the signal list —
  never trusted from the file — duplicate symbols and malformed
  fields rejected fail-closed, a corrupt latest snapshot raises
  instead of silently diffing against an older convenient one.
  Ordering is by timestamp + same-second suffix, not lexicographic
  (`...-020000-2.json` sorts *before* `...-020000.json` as a string;
  caught by test). A direction flip is labelled honestly: new action,
  dropped to WAIT, or REVERSED (LONG↔SHORT).
- **Typed errors + load-once catalog (v0.3.0, patterns from `ccxt`,
  MIT).** `errors.py`: `ScannerError` base with `FetchRefused`
  (SSRF gate — never retried), `TransientError` (network/429/5xx —
  the only kind retried, with backoff), `UpstreamError` (other 4xx —
  never retried). The old code retried *every* exception three times,
  including 400s that could never succeed. `universe.py`: one
  canonical coin record (`normalize_coin`, fixed key order, symbol
  uppercased) shared by the top-N and gainer-pool fetchers, and a
  `Universe` catalog loaded once per run (`top` / `gainer_pool` /
  `effective`) that every consumer validates against instead of
  re-deriving — the `load_markets` shape. A contract test asserts both
  fetch paths (urllib + curl) refuse the same bad URLs before any
  network or subprocess is touched.
- **SSRF-hardened fetching (v0.2.0).** All fetches go through
  `secure_fetch.py`: HTTPS-only, host allowlist (CoinGecko, Hyperliquid,
  Binance spot + futures), no credentials in URLs, encoded-IP hostnames
  rejected before DNS, every resolved IP must be public (with one
  documented exception: the 198.18.0.0/15 benchmarking range used by
  some egress proxies), and redirects are never followed — neither by
  urllib nor by the curl fallback. A URL that fails validation is
  refused before any socket is opened. Residual gap, stated honestly:
  DNS is resolved before the fetch and again during it, so a hostile
  DNS server could answer differently the second time (rebinding /
  TOCTOU); fully closing that needs IP pinning, out of scope for a
  read-only CLI.
- **Trust boundaries (from `hunt-jwt-crypto` / `hunt-graphql`,
  Claude-BugHunter, MIT).** This scanner has no auth and no mutations,
  but the same "attacker-controlled string reaches a dangerous sink"
  shape applies: never trust an identity claim from a token/header the
  sender wrote (if auth is ever added, `alg` must be allowlisted
  server-side, `kid`/`jku`/`x5u`/`jwk` never trusted from the token,
  `exp` enforced); never trust an ID from one endpoint when calling
  another (treat it as untrusted data); never send a URL/parameter
  taken from external input to a fetcher without the allowlist above;
  bound pagination/batch/depth and time out every request; and
  distinguish "endpoint is open" (informational) from "sensitive data
  is exposed" (real impact) in any report.

## Tests

Offline unit tests with synthetic candles (no network):

```bash
python -m unittest discover -s tests -v
```

## Limitations (read before using)

- This is a **screener, not a backtested strategy**. Scores were not
  validated out-of-sample; past alignment does not predict future moves.
- Signals are computed from Hyperliquid candles, not Binance candles.
- CoinGecko free tier is rate-limited; a full top-250 run takes several
  minutes (sleeps between paginated calls).
- OI change is only meaningful when runs are far enough apart.
- Nothing here is financial advice.

## License

MIT — see [LICENSE](LICENSE).
