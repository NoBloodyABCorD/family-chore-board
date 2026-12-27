"""What parents change about the household itself: the children, the settings and the order of things."""

import json
import sqlite3
from datetime import datetime, timedelta

from ..db import get_setting, set_setting, write
from . import avatar, rules

AWAY = "9999-12-31"  # the last day of a rest that has not ended


# Children --------------------------------------------------------------------------

def hidden_children(db) -> list[sqlite3.Row]:
    return db.execute("SELECT * FROM children WHERE active = 0 ORDER BY sort, id").fetchall()


def add_child(db, name: str) -> int:
    """At the end of the board, in a color no other child there has, while there are any."""
    with write(db):
        return _add_child(db, name)


def _add_child(db, name, color=None) -> int:
    taken = {r["color"] for r in db.execute("SELECT color FROM children WHERE active = 1")}
    color = color or next((c for c in avatar.COLORS if c not in taken), avatar.COLORS[0])
    return db.execute("INSERT INTO children (name, color, sort) SELECT ?, ?, COALESCE(MAX(sort), -1) + 1 FROM children",
                      (name, color)).lastrowid


def show_child(db, child_id: int, shown: bool, now: datetime) -> bool:
    """Take a child off the board or bring them back. Stars, jobs and history stay either way.

    Nothing counts as missed for the time away: the caller has swept up to here."""
    with write(db):
        cursor = db.execute("UPDATE children SET active = ? WHERE id = ? AND active <> ?", (shown, child_id, shown))
        if cursor.rowcount and not shown:  # the hero's gear rests too
            db.execute("INSERT INTO hero_rests (child_id, first_on, last_on) VALUES (?, ?, ?)", (child_id, now.date().isoformat(), AWAY))
        elif cursor.rowcount:
            db.execute("UPDATE hero_rests SET last_on = ? WHERE child_id = ? AND last_on = ?",
                       (now.date().isoformat(), child_id, AWAY))
            db.execute("UPDATE children SET sort = (SELECT MAX(sort) + 1 FROM children) WHERE id = ?", (child_id,))
            set_setting(db, "swept_until", rules.to_utc(now - rules.GRACE))
        return bool(cursor.rowcount)


def move(db, table: str, row_id: int, step: int) -> None:
    """One place up (-1) or down (1) among the rows that are switched on."""
    with write(db):
        ids = [r["id"] for r in db.execute(f"SELECT id FROM {table} WHERE active = 1 ORDER BY sort, id")]
        if row_id in ids and 0 <= (place := ids.index(row_id) + step) < len(ids):
            ids.remove(row_id)
            ids.insert(place, row_id)
            db.executemany(f"UPDATE {table} SET sort = ? WHERE id = ?", [(sort, i) for sort, i in enumerate(ids)])


# Settings --------------------------------------------------------------------------

def is_set_up(db) -> bool:
    return get_setting(db, "family_name") is not None


def start(db, family_name: str, timezone: str, children: list[dict]) -> None:
    """The first setup, once."""
    with write(db):
        if is_set_up(db):
            return
        set_setting(db, "family_name", family_name)
        set_setting(db, "timezone", timezone)
        set_setting(db, "setup_read", "1")  # a setup.toml that appears later is not read
        for child in children:
            _add_child(db, child["name"], child["color"])


def save_settings(db, values: dict, now: datetime) -> None:
    """now is in the new time zone."""
    with write(db):
        if values["timezone"] != get_setting(db, "timezone", "UTC"):
            set_setting(db, "timezone", values["timezone"])
            # A deadline that the change jumps over is not held against a child.
            set_setting(db, "swept_until", rules.to_utc(now - rules.GRACE))
        set_setting(db, "family_name", values["family_name"])
        set_setting(db, "week_start", str(values["week_start"]))
        set_setting(db, "look", json.dumps(values["look"]))
        set_setting(db, "award_presets", json.dumps(values["presets"]))
        week = rules.week_start(now.date(), values["week_start"])
        db.execute("UPDATE family_goals SET starts_on = ?, ends_on = ? WHERE repeats_weekly = 1",
                   (week.isoformat(), (week + timedelta(days=6)).isoformat()))
