"""A temporary database, a clock the test moves, and a small invented family."""

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from app import create_app
from app.db import get_db
from app.services import rules

ZONE = ZoneInfo("America/New_York")
DAY = date(2026, 12, 30)  # a Wednesday; its goal week is Saturday 26 December to Friday 1 January
SETUP = """
family_name = "Test House"
timezone = "America/New_York"
award_presets = [{label = "Kind words", stars = 1}]
[[children]]
id = 1
name = "Otis"
[[children]]
id = 2
name = "Wren"
color = "pink"
[[children]]
id = 3
name = "Juniper"
[goal]
title = "Movie trip"
target = 500
[[rewards]]
title = "Game time"
cost = 15
"""


def at(hour, minute=0, day=DAY, second=0):
    return datetime.combine(day, time(hour, minute, second), ZONE)


class House:
    """The app, its database and a clock."""

    def __init__(self, folder, now):
        self.folder, self.now = folder, now
        self.app = create_app({"DATA_DIR": folder, "UTCNOW": lambda: self.now.astimezone(UTC), "TESTING": True})

    def restart(self, reread=False):
        """reread: as an install from before setup.toml was read only once."""
        if reread:
            self.db.execute("DELETE FROM settings WHERE key = 'setup_read'")
        self.app = create_app({"DATA_DIR": self.folder, "UTCNOW": lambda: self.now.astimezone(UTC)})

    def task(self, child=1, points=10, days=range(7), created=None, **columns):
        row = {"child_id": child, "kind": "chore", "title": "Job", "points": points,
               "active_from": rules.to_utc(created or at(0))} | columns
        if row.get("due_date"):
            row["kind"], days = "oneoff", ()
        task_id = self.db.execute(f"INSERT INTO tasks ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                                  list(row.values())).lastrowid
        self.db.executemany("INSERT INTO task_days VALUES (?, ?)", [(task_id, d) for d in days])
        return task_id

    def meal(self, **columns):
        """A job with two choices. Returns it, then the choices."""
        task = self.task(title="Dinner", points=5, **columns)
        return task, *(self.db.execute("INSERT INTO task_options (task_id, title, points) VALUES (?, ?, ?)",
                                       (task, title, points)).lastrowid for title, points in (("Ate all", 5), ("Ate some", 2)))

    def extras(self, task):
        """Two things to do on top of a job, for 2 stars and 1."""
        return [self.db.execute("INSERT INTO task_extras (task_id, title, icon, points) VALUES (?, ?, '🍽️', ?)", (task, title, points)).lastrowid
                for title, points in (("Dishes away", 2), ("No complaints", 1))]

    def bedtime(self, children=(1, 2, 3), **columns):
        row = {"title": "Bedtime", "quick_until": "20:30", "quick_bonus": 5} | columns
        routine = self.db.execute(f"INSERT INTO routines ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                                  list(row.values())).lastrowid
        self.db.executemany("INSERT INTO routine_days VALUES (?, ?)", [(routine, d) for d in range(7)])
        self.db.executemany("INSERT INTO routine_children VALUES (?, ?)", [(routine, c) for c in children])
        steps = [self.db.execute("INSERT INTO routine_steps (routine_id, title) VALUES (?, ?)",
                                 (routine, f"Step {i}")).lastrowid for i in range(1, 5)]
        return routine, steps

    def earn(self, child, stars, now):
        task = self.task(child, stars, due_date=now.date().isoformat())
        rules.approve(self.db, rules.tap_task(self.db, task, now.date(), now), now)

    def balance(self, child):
        return rules.balance(self.db, child)

    def goal(self, now):
        return rules.goal_progress(self.db, rules.running_goals(self.db, now)[0])

    def scalar(self, sql, *args):
        return self.db.execute(sql, args).fetchone()[0]


@pytest.fixture
def house(tmp_path):
    (tmp_path / "setup.toml").write_text(SETUP, encoding="utf-8")
    house = House(tmp_path, at(0))
    with house.app.app_context():
        house.db = get_db()
        yield house
