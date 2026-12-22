"""Live coverage / consistency / speed check against Facebook Marketplace.

Runs the real search (same code as a normal run) several times, each as a fresh logged-out
visitor with a cool-down in between, and measures for every model:

  coverage     share of all posts found by ANY run that THIS run found (1.0 = missed nothing)
  consistency  overlap between runs (|A and B| / |A or B|; 1.0 = identical results)
  thin pages   search pages Facebook cut short (after the automatic redo)
  time         seconds per run

"Posts" = listings that pass the model/price/year/state filters on the search card (mileage
and post age need the post opened, so they aren't part of this check). The union of all runs
is the best available reference: Facebook offers no complete list to compare against.

    python tests/live_check.py                 # 2 runs, 4-door group, 120 s apart
    python tests/live_check.py --runs 3 --gap 180

A JSON report is written to tests/reports/ for later comparison.
"""
import argparse
import json
import sys
import time
import tomllib
from datetime import datetime
from itertools import combinations
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import fbm_scraper as f  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

REPORTS = ROOT / "tests" / "reports"


def matching_ids(cards: list[dict], flt: dict) -> set[str]:
    card_rules = {k: v for k, v in flt.items() if k not in ("require_mileage", "max_age_days")}
    return {c["id"] for c in cards
            if f.check(f.parse_card(c["id"], "", c["text"]), card_rules) is None}


def one_run(cfg: dict, searches: list[dict]) -> dict:
    con = f.db()
    with sync_playwright() as p:
        ctx = f.open_browser(p, headless=True)
        f.reset_fb_session(ctx)
        ctx.route("**/*", f.block_heavy)
        for pg in ctx.pages:
            pg.close()
        t0 = time.monotonic()
        cards, found, filters = f.search_all(ctx, cfg, searches, con)
        seconds = time.monotonic() - t0
        ctx.close()
    return {
        "seconds": round(seconds, 1),
        "pages": len(found),
        "thin_pages": sum(len(c) < f.THIN_PAGE for c in found.values()),
        "cards_per_page": sorted(len(c) for c in found.values()),
        "ids": {name: sorted(matching_ids(cards[name], filters[name])) for name in cards},
    }


def summarize(runs: list[dict]) -> dict:
    models = sorted(runs[0]["ids"])
    out = {}
    for m in models:
        sets = [set(r["ids"][m]) for r in runs]
        union = set().union(*sets)
        cov = [round(len(s) / len(union), 3) if union else 1.0 for s in sets]
        jac = [round(len(a & b) / len(a | b), 3) if (a | b) else 1.0 for a, b in combinations(sets, 2)]
        out[m] = {"union": len(union), "per_run": [len(s) for s in sets], "coverage": cov,
                  "consistency": jac, "missed_by_some_run": sorted(union - set.intersection(*sets))}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--gap", type=int, default=120, help="seconds between runs")
    ap.add_argument("--group", default=None, help="default: config default_groups")
    ap.add_argument("--max-tabs", type=int, default=None, help="override search pages per batch")
    ap.add_argument("--pause", type=float, default=None, help="override seconds between batches")
    args = ap.parse_args()

    cfg = tomllib.loads((ROOT / "config.toml").read_text())
    if args.max_tabs:
        cfg["max_tabs"] = args.max_tabs
    if args.pause is not None:
        cfg["batch_pause"] = args.pause
    groups = {g.lower() for g in (args.group.split(",") if args.group else cfg.get("default_groups", []))}
    searches = [s for s in cfg["search"] if not groups or s.get("group", "").lower() in groups]

    runs = []
    for i in range(args.runs):
        if i:
            print(f"cooling down {args.gap}s ...")
            time.sleep(args.gap)
        r = one_run(cfg, searches)
        runs.append(r)
        print(f"run {i + 1}: {r['seconds']}s, {r['pages']} pages, {r['thin_pages']} cut short, "
              + ", ".join(f"{m}={len(v)}" for m, v in r["ids"].items()))

    summary = summarize(runs)
    print("\nmodel            union  per run        coverage per run    consistency")
    for m, s in summary.items():
        print(f"{m:16} {s['union']:5}  {str(s['per_run']):14} {str(s['coverage']):19} {s['consistency']}")

    REPORTS.mkdir(parents=True, exist_ok=True)
    path = REPORTS / f"live-{datetime.now():%Y%m%d-%H%M}.json"
    path.write_text(json.dumps({"when": datetime.now().isoformat(timespec="seconds"),
                                "searches": [s["name"] for s in searches],
                                "locations": cfg.get("locations"), "max_tabs": cfg.get("max_tabs"),
                                "batch_pause": cfg.get("batch_pause"), "runs": runs, "summary": summary},
                               indent=1), encoding="utf-8")
    print(f"\nreport: {path}")
    return summary


if __name__ == "__main__":
    main()
