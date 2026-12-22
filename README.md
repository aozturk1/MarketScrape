# FB Marketplace scraper

Pulls Marketplace search results in your own logged-in Chrome profile and filters them locally,
because FB's filters ignore half of what you set.

## Setup (one time)
```
pip install -r requirements.txt
playwright install chromium
python fbm_scraper.py --login      # log in to FB in the window that opens, then press Enter
```

## Run
```
python fbm_scraper.py                     # all searches in config.toml
python fbm_scraper.py --search utility    # one search
python fbm_scraper.py --new-only          # only listings not seen before
python fbm_scraper.py --show-rejects      # see why each listing was dropped (tune filters)
```
Results: `output/latest.html` (photo grid, new listings first, then cheapest) and a timestamped CSV.
`seen.db` tracks what you've already seen and flags price drops.

## Config
Edit `config.toml`. Global `[filters]` apply to every search; a search's `[search.filters]` overrides
a key entirely (including `exclude_any`, so repeat the global terms if you override it).

| filter | meaning |
|---|---|
| min_price / max_price | price bounds (min_price kills the $1 bait listings) |
| min_year / max_year | parsed from the title; `require_year = false` keeps titles without one |
| max_mileage / min_mileage | parsed from the card; `require_mileage = true` drops cards with no miles shown |
| include_any | title must contain at least one of these |
| exclude_any | title/card text must contain none of these |
| allowed_states | drops listings outside these states |

## Notes
- Scraping is against FB's terms. Run it at a human pace (it already pauses between scrolls) and
  don't run it every few minutes, or the account can get rate-limited or flagged. Use a throwaway
  account if you're worried.
- If cards stop parsing, FB changed its markup. Run with `--show-rejects` and look at the raw text.
