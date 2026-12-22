"""When to run: fixed daily slots (every N hours within active hours), one catch-up after sleep,
never inside the minimum gap after any run."""
import threading
from datetime import date, datetime, timedelta


def slots(day: date, every_hours: int, start_hour: int, end_hour: int) -> list[datetime]:
    out, h = [], start_hour
    while h < end_hour:
        out.append(datetime(day.year, day.month, day.day, h))
        h += max(1, every_hours)
    return out


def _day_slots(day: date, sched: dict) -> list[datetime]:
    return slots(day, sched["every_hours"], sched["start_hour"], sched["end_hour"])


def latest_slot(now: datetime, sched: dict) -> datetime | None:
    for back in range(0, 8):
        past = [s for s in _day_slots((now - timedelta(days=back)).date(), sched) if s <= now]
        if past:
            return past[-1]
    return None


def next_run(now: datetime, sched: dict) -> datetime | None:
    if not sched.get("enabled", True):
        return None
    for ahead in range(0, 8):
        future = [s for s in _day_slots((now + timedelta(days=ahead)).date(), sched) if s > now]
        if future:
            return future[0]
    return None


def due(now: datetime, sched: dict, last_scheduled: datetime | None, last_any: datetime | None,
        min_gap: timedelta) -> bool:
    if not sched.get("enabled", True):
        return False
    if not sched["start_hour"] <= now.hour < sched["end_hour"]:
        return False                             # missed slots wait for active hours (no 3am alerts)
    slot = latest_slot(now, sched)
    if slot is None:
        return False
    if last_scheduled is not None and last_scheduled >= slot:
        return False                             # this slot (or a later catch-up) already ran
    if last_any is not None and now - last_any < min_gap:
        return False                             # too soon after any run; try again next tick
    return True


class Scheduler:
    def __init__(self, store, runner, tick_seconds: int = 30):
        self.store, self.runner, self.tick_seconds = store, runner, tick_seconds
        self._stop = threading.Event()
        self._thread = None

    def tick(self, now: datetime | None = None) -> bool:
        now = now or datetime.now()
        st = self.store.settings()
        last_s = self.store.last_run("schedule")
        last_a = self.store.last_run()
        if due(now, st["schedule"],
               datetime.fromisoformat(last_s["started"]) if last_s else None,
               datetime.fromisoformat(last_a["started"]) if last_a else None,
               timedelta(minutes=st["min_gap_minutes"])):
            return self.runner.start(st["schedule"]["groups"], "schedule")
        return False

    def _loop(self):
        while not self._stop.wait(self.tick_seconds):
            try:
                self.tick()
            except Exception as e:               # keep scheduling even if one tick fails
                print(f"scheduler tick failed: {e}")

    def start(self):
        self._thread = threading.Thread(target=self._loop, name="marketplace-scheduler", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
