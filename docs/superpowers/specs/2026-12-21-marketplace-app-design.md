# Marketplace Watcher App: design

Date: 2026-12-21
Status: approved in conversation, awaiting spec review

## 1. Goal and success criteria

Turn the command-line Facebook Marketplace scraper into a personal app the owner can use from
their phone, anywhere, instead of editing `config.toml` and running commands.

The owner asked for:
- **Edit searches** (add/remove models, change price, miles, years) without touching files.
- **Run & schedule** (run now, see last/next run, whether Facebook limited it, switch the
  schedule and notifications on/off).
- **Use it on the phone, from anywhere** (not just home Wi-Fi).
- **Notifications for new posts** (already working via ntfy + Windows; must keep working).
- **Keep scraping logged out.**
- Later: **eBay** and **OfferUp** as additional sources; later still, **move to the cloud**.

Success means:
1. From the phone, away from home, the owner can open the app, edit a search, tap Run now and
   see the new results, without using the PC keyboard.
2. Scheduled runs and new-post notifications keep working at least as well as today
   (every 3 h, 8am-10pm, 4-door group by default).
3. Search speed and coverage are unchanged from the current engine (about 40-60 s for the 4-door
   group, cut-short pages redone automatically), proven by the existing live check.
4. All existing offline tests still pass; new features are covered by offline tests.

Out of scope for this spec (each gets its own spec later): the eBay source, the OfferUp source,
and the cloud move. This design leaves clear seams for them (section 7).

### Assumptions (not stated by the owner, chosen as defaults)
- Single user (the owner); no accounts or sharing.
- Runs on the owner's Windows PC; the PC must be on for runs and remote access, same as today.
- Phone access through Tailscale (free); no password while access is limited to Tailscale.

## 2. Approach

**A now, B later.** A local web app on the PC, reachable from the phone over Tailscale (A).
The structure keeps the move to a cloud server (B) a deployment change: built-in scheduler
(no Windows-only scheduling), all state in one database, sources behind an interface, and
Windows-only features (pop-ups) optional.

Rejected for now: cloud hosting first (Facebook limits/blocks data-center connections far more
than home ones, and it costs monthly); a desktop-only program (no phone editing or running).

## 3. Architecture

Five units, each with one job:

| Unit | Job | Depends on |
|---|---|---|
| **Sources** | "Search for these phrasings in this area, return listings." Facebook source = today's engine (`search_all`, card parsing, post reading). eBay/OfferUp added later with the same interface. | Playwright (Facebook) |
| **Store (SQLite)** | Listings, searches, settings, run history, notification history. Replaces `config.toml` as the editable source of searches; keeps `seen.db` data. | sqlite3 |
| **Runner + scheduler** | Executes one run at a time (sources -> filters -> post details -> store -> new -> notify), records the run; schedules runs inside the app process. | Sources, Store, Notifier |
| **Web app** | Phone-first pages and form handlers (FastAPI, server-rendered HTML). | Store, Runner |
| **Notifier** | ntfy push (always) and Windows pop-ups (only on Windows, optional). | ntfy.sh, winotify |

### Source interface

```
class Source:
    name: str                                   # "facebook", later "ebay", "offerup"
    def search(self, search: Search, areas: list[Area], progress) -> SourceResult
        # SourceResult: listings (normalized Listing objects) + page stats
        #               (pages, pages cut short) for run history
```

Filtering (price, miles, years, include/exclude words, post age, state, require mileage) stays
source-independent and runs on normalized listings, exactly as `check()` does today.

### Data model (SQLite)

- `searches`: id, name, group, enabled, phrasings (list), min/max price, max miles,
  min/max year, include words, exclude words, sources (list), created/updated.
- `groups`: name, enabled, on_schedule.
- `settings`: key/value (schedule interval, active hours, areas, notification switches,
  ntfy topic, max alerts per run, minimum gap between runs).
- `listings`: today's `seen` table (id, first_seen, last_seen, price history, mileage, post
  date, description, data) plus `source`.
- `runs`: id, trigger (schedule/manual), started, finished, status
  (ok/limited/failed), groups, pages, pages cut short, new count, error text, timings.
- `notifications`: listing id, sent at, channel (prevents duplicate alerts).

Migration on first start: import every `[[search]]`, `[filters]`, `locations`, `[notify]` and
schedule-related value from `config.toml`; keep `seen.db` rows; mark the import done so it runs
once. `config.toml` stays as a backup but is no longer read after import.

## 4. Screens (phone-first, bottom tab bar, also fine on PC)

1. **Home**: last run (time, duration, new found, "limited" warning), next scheduled run,
   **Run now** (default group or pick groups), schedule on/off, notifications on/off,
   newest finds (tap to open the post).
2. **Results**: today's listing cards (photo, price, miles, location, post age, NEW/flags),
   group tabs, sort by newest / price / miles / year.
3. **Searches**: searches grouped, on/off per search and per group; edit form
   (name, group, phrasings one per line, price min/max, max miles, year from/to, include words,
   exclude words, sources); add and delete. Validation: max price > min price, year from <=
   year to, at least one phrasing and one include word, numbers non-negative.
4. **Schedule & settings**: interval (every N hours), active hours, groups on the schedule,
   notification switches (phone, PC), ntfy topic, max alerts per run, areas on/off.
5. **Run history**: list of runs (time, duration, pages, cut short, new, status); tap for detail
   including error text.

Installable to the phone home screen (web app manifest + icon).

## 5. Runs, scheduling, errors

Run lifecycle:
1. Trigger: scheduler or Run now. **One run at a time**; a second request while running shows
   "a run is in progress" (no queueing).
2. **Too-soon guard**: if the last run started less than the minimum gap ago (default 45 min),
   Run now asks to confirm ("Facebook may cut this short"). Scheduled runs never violate it.
3. Searching runs in a background worker so the web app stays responsive; Home shows progress
   ("searching 24/40 pages", "reading posts 3/7").
4. Filter -> read posts (mileage/age/description, cached) -> store -> new = first seen and
   listed within `new_days` -> notify -> save run record.

Scheduling: every N hours within active hours (default 3 h, 8am-10pm), only enabled groups
marked "on schedule" (default 4-door). If the PC was asleep/off at a scheduled time, run **once**
when it's back (no backlog).

Errors:
- Cut-short pages: automatic redo (existing). If most pages stay short, run status = `limited`
  (warning on Home and in history; no push alert).
- Crash in a run: status = `failed` with the error text; the scheduler continues.
- Notification failure: logged on the run; run still succeeds.
- App start: a Windows startup entry launches the app (hidden) at login; the existing
  "Marketplace 4-door alerts" scheduled task is removed once the app's scheduler is running.

## 6. Access and security

- The server listens on `127.0.0.1` and the PC's Tailscale address only (port 8787); requests
  from other networks are refused.
- Phone: install Tailscale, same account; open `http://<pc-name>:8787`; Add to Home Screen.
- No Facebook credentials stored (logged-out scraping).
- State-changing requests (forms, Run now) require a per-session token / same-origin check.
- ntfy topic shown only in Settings.

## 7. Seams for later work (not built now)

- **eBay source**: official Browse API with a free developer key; normalized into Listing;
  per-search "Sources" checkbox; works from home or cloud.
- **OfferUp source**: logged-out page scraping like Facebook, own tests and live check.
- **Cross-source duplicates**: same car on two sites merged by the existing dedupe rules plus
  source badge.
- **Cloud move (B)**: one container (app + Playwright), database file on a volume (or hosted
  DB), add a login password, disable Windows pop-ups. **Gate**: run the live coverage check from
  the cloud server first; Facebook may block data-center connections.

## 8. Testing

Keep: all current offline tests (80) and the live check (`tests/live_check.py`).

New offline tests:
- Search form validation (each rule above), add/edit/delete round-trip through the database.
- `config.toml` import: every current search, filter and setting lands correctly; import runs
  once.
- Scheduler: next-run calculation, active hours, minimum gap, one-run-at-a-time lock, single
  catch-up after sleep.
- Runner with a fake source: new detection, notification de-duplication, run records for
  ok/limited/failed.
- Web app via a test client: every page renders; Run now, toggles and forms change state;
  requests without the session token are rejected.
- Notifier with fakes (nothing actually sent).

Live: the existing coverage/consistency/speed check must show no regression after the engine is
moved behind the Source interface.
