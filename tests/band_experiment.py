"""Experiment: does splitting a search into price bands find posts the 73-card cap hides?
Also loads every page in ONE batch (no cool-downs) to test the speed limit.

    python tests/band_experiment.py [--max-tabs 48] [--models gr-corolla,integra-type-s]
"""
import argparse, json, sys, time, tomllib
from datetime import datetime
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))
import fbm_scraper as f  # noqa: E402
from live_check import matching_ids  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

BANDS = [(5000, 35000), (35000, 40000), (40000, 45000)]

ap = argparse.ArgumentParser()
ap.add_argument("--max-tabs", type=int, default=48)
ap.add_argument("--models", default="gr-corolla,integra-type-s")
args = ap.parse_args()
cfg = tomllib.loads((ROOT / "config.toml").read_text())
S = {s["name"]: s for s in cfg["search"]}
models = args.models.split(",")
urls = {}
for m in models:
    s = S[m]
    for lo, hi in BANDS:
        for loc in cfg["locations"]:
            urls[f"{m}|{lo}-{hi}@{loc}"] = f.build_url({**s, "url_params": {"minPrice": lo, "maxPrice": hi}}, loc, newest_first=False)
with sync_playwright() as p:
    ctx = f.open_browser(p, headless=True); f.reset_fb_session(ctx); ctx.route("**/*", f.block_heavy)
    for pg in ctx.pages: pg.close()
    t0 = time.monotonic()
    found = f.scrape_in_batches(ctx, urls, dict.fromkeys(urls, 25), args.max_tabs, None, cfg.get("batch_pause", 30))
    secs = time.monotonic() - t0
    ctx.close()
base = json.loads(max((ROOT / "tests/reports").glob("live-*.json")).read_text(encoding="utf-8"))
out = {"when": datetime.now().isoformat(timespec="seconds"), "seconds": round(secs, 1), "pages": len(urls),
       "max_tabs": args.max_tabs, "cards_per_page": sorted(len(c) for c in found.values()), "models": {}}
for m in models:
    flt = f.merge_filters(cfg["filters"], S[m]["filters"])
    ids = set()
    for j, cards in found.items():
        if j.startswith(m + "|"):
            ids |= matching_ids(cards, flt)
    ref = set().union(*[set(r["ids"][m]) for r in base["runs"]])
    out["models"][m] = {"banded": len(ids), "baseline_union": len(ref), "new_from_bands": sorted(ids - ref),
                        "baseline_missed_by_bands": sorted(ref - ids)}
    print(f"{m}: bands found {len(ids)}, baseline union {len(ref)}, NEW {len(ids - ref)}, bands missed {len(ref - ids)}")
print(f"{len(urls)} pages in {secs:.0f}s with max_tabs={args.max_tabs}; cards/page min {out['cards_per_page'][0]} "
      f"median {out['cards_per_page'][len(urls)//2]} max {out['cards_per_page'][-1]}")
(ROOT / "tests/reports" / f"bands-{datetime.now():%Y%m%d-%H%M}.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
