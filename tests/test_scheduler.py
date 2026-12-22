import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.scheduler import Scheduler, due, latest_slot, next_run, slots  # noqa: E402

SCHED = {"enabled": True, "every_hours": 3, "start_hour": 8, "end_hour": 22, "groups": ["4-door"]}
GAP = timedelta(minutes=45)


def at(h, m=0, d=21):
    return datetime(2026, 12, d, h, m)


def test_slots_every_3h_8_to_22():
    assert [s.hour for s in slots(date(2026, 12, 21), 3, 8, 22)] == [8, 11, 14, 17, 20]


def test_next_run_same_day_and_next_day():
    assert next_run(at(9), SCHED) == at(11)
    assert next_run(at(21), SCHED) == at(8, d=22)
    assert next_run(at(9), {**SCHED, "enabled": False}) is None


def test_latest_slot_crosses_midnight():
    assert latest_slot(at(2), SCHED) == at(20, d=20)


def test_due_at_slot_once():
    assert due(at(11, 1), SCHED, last_scheduled=at(8), last_any=at(8), min_gap=GAP) is True
    assert due(at(11, 5), SCHED, last_scheduled=at(11, 1), last_any=at(11, 1), min_gap=GAP) is False


def test_wake_after_missed_slots_runs_once():
    # asleep from 9am to 3:10pm: missed 11am and 2pm
    assert due(at(15, 10), SCHED, last_scheduled=at(8), last_any=at(8), min_gap=GAP) is True
    assert due(at(15, 12), SCHED, last_scheduled=at(15, 10), last_any=at(15, 10), min_gap=GAP) is False
    assert due(at(17, 1), SCHED, last_scheduled=at(15, 10), last_any=at(15, 10), min_gap=GAP) is True


def test_not_due_inside_min_gap_of_manual_run():
    assert due(at(11, 5), SCHED, last_scheduled=at(8), last_any=at(10, 40), min_gap=GAP) is False
    assert due(at(11, 30), SCHED, last_scheduled=at(8), last_any=at(10, 40), min_gap=GAP) is True


def test_disabled_never_due():
    assert due(at(11, 1), {**SCHED, "enabled": False}, None, None, GAP) is False


class FakeStore:
    def __init__(self, last=None):
        self.last = last

    def settings(self):
        return {"schedule": SCHED, "min_gap_minutes": 45}

    def last_run(self, trigger=None):
        return {"started": self.last.isoformat()} if self.last else None


class FakeRunner:
    def __init__(self):
        self.started = []

    def start(self, groups, trigger):
        self.started.append((groups, trigger))
        return True


def test_tick_starts_scheduled_run():
    r = FakeRunner()
    assert Scheduler(FakeStore(at(8)), r).tick(at(11, 1)) is True
    assert r.started == [(["4-door"], "schedule")]


def test_no_catch_up_outside_active_hours():
    # PC wakes at 3am after missing the 8pm slot: wait for 8am instead of alerting at night
    assert due(at(3), SCHED, last_scheduled=at(17, d=20), last_any=at(17, d=20), min_gap=GAP) is False
    assert due(at(8, 1), SCHED, last_scheduled=at(17, d=20), last_any=at(17, d=20), min_gap=GAP) is True
