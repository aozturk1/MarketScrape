# Marketplace Watcher app

## Install (once)
1. `python -m pip install --user -r requirements.txt`
2. Install Tailscale on this PC and your phone, same account.
3. In an **administrator** PowerShell in this folder: `.\install_app.ps1`
4. Turn on HTTPS once: `tailscale serve --bg 8787` (approve "Serve" in the Tailscale admin page it links to).
5. On this PC open http://localhost:8787. On the phone (Tailscale app connected, same account) open
   **https://<pc-name>.<tailnet>.ts.net**, then Share -> **Add to Home Screen**.
   Traffic is encrypted by Tailscale either way; the HTTPS address just gives the browser a real certificate,
   so it stops warning when forms are sent.

## Use
- **Home**: Run now, last/next run, schedule and alert switches, newest finds.
- **Results**: listings per group, sort by newest/price/miles/year.
- **Searches**: add/edit/delete searches, switch searches or whole groups on/off.
- **Settings**: schedule (every N hours, active hours, groups), alerts (phone/PC, ntfy topic), areas.
- **Runs**: history with status ok / limited / failed and errors.

Your searches now live in the app's database (seen.db); `config.toml` was imported on first start and is only
used by the command-line tool (`python fbm_scraper.py`).

## Stop / uninstall
`Stop-ScheduledTask -TaskName "Marketplace app"`; `Unregister-ScheduledTask -TaskName "Marketplace app"`.
