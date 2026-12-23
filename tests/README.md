# Proving the scraper: speed, coverage, consistency

## Run the tests

```
python -m pytest tests -q                         # offline: no Facebook, a few seconds
python tests/live_check.py --runs 2 --gap 120     # live: coverage + consistency + speed, writes tests/reports/live-*.json
$env:FBM_LIVE=1; python -m pytest tests/test_live.py -s     # live, as pass/fail tests (PowerShell)
```

Run live checks as the first Facebook session of the day: Facebook limits back-to-back
sessions, which shows up as "cut short" pages (stuck at ~15 cards).

## What the live check measures

- **coverage**: of every post any run found, the share THIS run found (1.0 = missed nothing)
- **consistency**: overlap between two runs (1.0 = identical)
- **cut short**: pages Facebook limited (still short after the automatic redo)

There is no complete list from Facebook to compare against, so the union of all runs is the reference.

## Results on 2026-12-18 (4-door: GR Corolla x3 phrasings, Civic Type R, Integra Type S; 8 AZ areas = 40 pages)

| setup | time | cut short | GR Corolla | Type R | Integra |
|---|---|---|---|---|---|
| 3 batches + 30 s cool-downs (old) | 119 s / 128 s | 0 / 0 | 21 / 23 | 4 / 4 | 2 / 3 |
| 1 batch, right after another session | 125 s | 40 (all) | 19 | 3 | 1 |
| **1 batch (current default)** | **40 s** | **0** | **23** | **4** | 2 |
| union of all runs (reference) | | | 23 | 4 | 3 |

Later finding (2026-12-22): when a page is cut short, Facebook has answered "Rate limit exceeded".
The scraper now stops scrolling at the first one, waits a minute, and retries once.

Findings:
1. **One batch is 3x faster** (40 s vs ~125 s). The limit is triggered by back-to-back
   *sessions*, not by how many pages load at once.
2. **A logged-out search page caps at ~73 cards** (measured 66-73 on every full page).
   Facebook mixes unrelated cars into those 73 and shuffles which real matches fit, so one run
   finds 83-100% of all posts; a missed post shows up on the next run (cars stay listed for weeks
   and on the results page for 14 days). `passes = 2` in config.toml searches twice per run for
   ~100% in one run, at ~2x the time.
3. **Extra phrasings matter, price bands don't**: "gr corolla" / "corolla gr" found GR Corollas
   "toyota gr corolla" missed; splitting into $5-35k/$35-40k/$40-45k bands found fewer, nothing new.
   Type R and Integra extra phrasings found nothing extra.
4. **Floor for this method**: each page needs its first load + ~2-3 scroll loads (~1-2 s each)
   to reach its 73 cards, so a full run can't go much below ~10-15 s even fully parallel.
   "100x faster" (~1.3 s for the whole run) is shorter than a single page load - not reachable
   by loading pages. Reading Facebook's data feed directly could be faster, but sending our own
   requests to it was blocked by Claude Code's safety check as unauthorized access, so it isn't used.

Raw reports are written to `tests/reports/` (not committed).
