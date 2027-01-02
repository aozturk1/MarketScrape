# MarketScrape

A self-hosted Facebook Marketplace watcher for Windows. It searches on a schedule, applies the filters
Facebook ignores (mileage, year, price, state, post age), and alerts your phone and PC to new matches.

- **Web app** for your PC and phone: results, search editing, schedule, alerts and run history
- **Real filtering**, including mileage read from the post's description
- **Several areas and wordings per search**, merged with duplicates removed
- **Alerts** through [ntfy](https://ntfy.sh) and Windows notifications
- **Runs logged out**, so no Facebook account is involved
- **Backs off** when Facebook says it's over the rate limit

## Setup

Needs Windows and Python 3.11+.

```powershell
python -m pip install -r requirements.txt
python -m playwright install chromium
Copy-Item config.example.toml config.toml
```

Edit `config.toml` with your areas, searches and a private `ntfy_topic`. It's ignored by git, because
anyone who knows the topic can read your alerts.

Then start the app and open http://localhost:8787:

```powershell
pythonw run_app.pyw
```

To start it automatically at logon, run `.\install_app.ps1` in an administrator PowerShell. This adds a
scheduled task named "Marketplace app" and a firewall rule that only lets Tailscale devices in.

### On your phone

1. Install [Tailscale](https://tailscale.com/download) on the PC and phone, using the same account.
2. On the PC, run `tailscale serve --bg 8787` and approve Serve on the page it links to.
3. On the phone, open `https://<pc-name>.<tailnet>.ts.net` and add it to your home screen.

The app has no password. It only accepts this PC and your Tailscale devices, so don't expose it to the internet.

## Using the app

| Page | What it does |
|---|---|
| Home | Your listings by group, sorted by newest, price, miles or year. GR Corolla, Type R, Type S and M3 cards say if the price is good or fair, and overpriced ones are hidden (prices in `app/market_prices.json`) |
| Searches | Add, edit or delete searches; switch searches or groups on and off; see each group's last run |
| Settings | Run now, last and next run, schedule, alerts and areas |

The app imports the config **once**, on first start. After that, change searches in the app: they live in
`seen.db`, and `config.toml` is only used by the command line.

A **limited** run means Facebook refused to load more results, so posts may be missing. Run less often or
use fewer searches and areas.

## Command line

```powershell
python fbm_scraper.py                     # default groups
python fbm_scraper.py --group 2-door      # one group
python fbm_scraper.py --search camry      # one search
python fbm_scraper.py --new-only          # only listings not seen before
python fbm_scraper.py --show-rejects      # why each listing was dropped
python fbm_scraper.py --config examples/snowgear.toml
```

Results go to `output/latest.html` and a CSV. The filters are explained in the comments in
[config.example.toml](config.example.toml).

## Project layout

| Path | Contents |
|---|---|
| `fbm_scraper.py` | Search, parsing, filters, alerts and command line |
| `app/` | FastAPI app: storage, runner, scheduler and pages |
| `run_app.pyw`, `install_app.ps1` | Launcher and Windows installer |
| `tests/` | Offline tests, plus optional live checks ([details](tests/README.md)) |
| `docs/` | Design spec and build plan |

## Tests

```powershell
python -m pytest tests -q
```

These run offline and never contact Facebook.

## Please note

Automated collection is against Facebook's terms. This is a personal project: keep runs infrequent and
use it at your own risk. It isn't affiliated with Meta.
