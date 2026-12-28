"""Everything that changes stars: taps, approvals, misses, manual points, rewards.

`now` is always an aware datetime in the household's time zone. Each public function that writes
opens its own transaction and raises RuleError when the action is not allowed.
"""

import json
import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

from ..db import get_setting, set_setting, write
from .scoring import Routine, Task, midnight_after

# The board can be up to 30 seconds old, and a child should get the value they saw.
# Taps and the missed sweep therefore run this far behind the clock.
GRACE = timedelta(seconds=60)

# A second tap on a waiting job takes it back. Within this time it is a double tap, and does nothing.
DOUBLE_TAP = timedelta(seconds=3)

# A job that is tapped each time it happens rests this long after a tap, so that eager tapping counts once.
REST = timedelta(minutes=10)

DAY_TYPES = ("school", "daycare", "home")

# For adding up what was earned: leaves out ledger lines (alias l) that a parent undid.
NOT_UNDONE = "NOT EXISTS (SELECT 1 FROM ledger u WHERE u.ref_type = 'ledger' AND u.ref_id = l.id)"


class RuleError(Exception):
    """The action is not allowed right now. The message is shown to parents."""


# Dates and times ---------------------------------------------------------------

def to_utc(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def from_utc(text: str, now: datetime) -> datetime:
    """A stored timestamp in the household's time zone."""
    return datetime.fromisoformat(text).astimezone(now.tzinfo)


def _time(text: str | None) -> time | None:
    return time.fromisoformat(text) if text else None


def _naive(when: datetime) -> datetime:
    return when.replace(tzinfo=None)


# Jobs and routines for a day -----------------------------------------------------

def task_rules(row) -> Task:
    return Task(row["quick_bonus"], _time(row["quick_until"]), _time(row["due_time"]),
                row["points"], row["miss_penalty"])


def task_options(db, task_id: int) -> list[sqlite3.Row]:
    """The choices of a job. Most jobs have none."""
    return db.execute("SELECT * FROM task_options WHERE task_id = ? AND active = 1 ORDER BY sort, id",
                      (task_id,)).fetchall()


def task_extras(db, task_id: int) -> list[sqlite3.Row]:
    """What a child can do on top of a job. Most jobs have none."""
    return db.execute("SELECT * FROM task_extras WHERE task_id = ? AND active = 1 ORDER BY sort, id",
                      (task_id,)).fetchall()


def tapped_extras(db, completion_id: int) -> list[sqlite3.Row]:
    """The extras of one tap, also those a parent unticked."""
    return db.execute("SELECT e.*, x.points AS worth, x.granted, x.tapped_at FROM completion_extras x "
                      "JOIN task_extras e ON e.id = x.extra_id WHERE x.completion_id = ? ORDER BY e.sort, e.id",
                      (completion_id,)).fetchall()


def routine_rules(row) -> Routine:
    return Routine(row["quick_bonus"], _time(row["quick_until"]), _time(row["due_time"]))


def quest_end(row, now: datetime) -> datetime | None:
    """Naive local time. row is a quest, with the day it is for when it is offered anew each day."""
    ends = [_naive(from_utc(row["expires_at"], now))] if row["expires_at"] else []
    if row["day"]:
        on = date.fromisoformat(row["day"])
        ends.append(datetime.combine(on, _time(row["due_time"])) if row["due_time"] else midnight_after(on))
    return min(ends, default=None)


def is_skip_day(db, on: date) -> bool:
    return db.execute("SELECT 1 FROM skip_days WHERE on_date = ?", (on.isoformat(),)).fetchone() is not None


def closes_at(db, rules: Task | Routine, on: date) -> datetime:
    """Naive local time. On a skip day nothing closes before midnight."""
    return midnight_after(on) if is_skip_day(db, on) else rules.closes_at(on)


def day_type(db, child_id: int, on: date) -> str:
    """home, school or daycare. A skip day is a home day, then the newest change counts, then the usual week."""
    if is_skip_day(db, on):
        return "home"
    return db.execute(
        """SELECT COALESCE(
             (SELECT day_type FROM day_changes WHERE child_id = :child AND :on BETWEEN first_on AND last_on
              ORDER BY id DESC LIMIT 1),
             (SELECT day_type FROM child_week WHERE child_id = :child AND weekday = :weekday), 'home')""",
        {"child": child_id, "on": on.isoformat(), "weekday": on.weekday()}).fetchone()[0]


def fits_day(db, row, child_id: int, on: date) -> bool:
    """True when a job or routine belongs to the kind of day the child has."""
    return not row["day_types"] or day_type(db, child_id, on) in row["day_types"].split(",")


def scheduled_tasks(db, on: date) -> list[sqlite3.Row]:
    rows = db.execute(
        """SELECT t.* FROM tasks t JOIN children c ON c.id = t.child_id
           WHERE t.kind <> 'quest' AND t.active = 1 AND c.active = 1
             AND (t.due_date = :on OR EXISTS
                  (SELECT 1 FROM task_days d WHERE d.task_id = t.id AND d.weekday = :weekday))
           ORDER BY t.sort, t.id""", {"on": on.isoformat(), "weekday": on.weekday()}).fetchall()
    return [t for t in rows if fits_day(db, t, t["child_id"], on)]


def scheduled_routines(db, on: date, child_id: int) -> list[sqlite3.Row]:
    """A routine the child has begun stays, also when the day turns into another kind."""
    rows = db.execute(
        """SELECT r.*, EXISTS (SELECT 1 FROM completions c JOIN routine_steps s ON s.id = c.step_id
                  WHERE s.routine_id = r.id AND c.child_id = :child AND c.on_date = :on
                    AND c.status <> 'rejected') AS begun FROM routines r
           JOIN routine_children rc ON rc.routine_id = r.id AND rc.child_id = :child
           JOIN routine_days d ON d.routine_id = r.id AND d.weekday = :weekday
           JOIN children c ON c.id = rc.child_id AND c.active = 1
           WHERE r.active = 1 ORDER BY r.sort, r.id""",
        {"child": child_id, "on": on.isoformat(), "weekday": on.weekday()}).fetchall()
    return [r for r in rows if r["begun"] or fits_day(db, r, child_id, on)]


def opened_after_closing(db, row, on: date, now: datetime) -> bool:
    """True when a job was added or rescheduled after its time had already passed that day."""
    closes = closes_at(db, task_rules(row), on).replace(tzinfo=now.tzinfo)
    return closes <= from_utc(row["active_from"], now)


def shows_later(row, on: date, now: datetime) -> bool:
    """True before the time a job or routine comes onto that day's board. It comes exactly on the minute."""
    return bool(row["from_time"]) and _naive(now) < datetime.combine(on, _time(row["from_time"]))


# Child actions -------------------------------------------------------------------

def _tap_time(on: date, now: datetime) -> datetime:
    """The naive local time a tap counts from. Refuses a page drawn for another day."""
    effective = _naive(now - GRACE)
    if on not in (now.date(), effective.date()):
        raise RuleError("That page was for another day.")
    return effective


def _require_open(db, rules, on: date, effective: datetime) -> None:
    if effective >= closes_at(db, rules, on):
        raise RuleError("The time for this is over.")


def tap_task(db, task_id: int, on: date, now: datetime, option_id: int | None = None) -> int:
    """Record a tap at its value right now. Returns the completion id.

    A job with choices needs one of them. Until a parent decides, the child can pick another: that is a
    new tap, so a parent who still sees the old choice cannot approve the new one by accident."""
    with write(db):
        effective = _tap_time(on, now)
        row = next((t for t in scheduled_tasks(db, on) if t["id"] == task_id), None)
        if row is None or opened_after_closing(db, row, on, now) or shows_later(row, on, now):
            raise RuleError("That job is not on today's board.")
        if db.execute("SELECT 1 FROM misses WHERE task_id = ? AND on_date = ?",
                      (task_id, on.isoformat())).fetchone():
            raise RuleError("The time for this is over.")
        rules, options = task_rules(row), task_options(db, task_id)
        if options or option_id is not None:
            option = next((o for o in options if o["id"] == option_id), None)
            if option is None:
                raise RuleError("Pick one of the choices.")
            rules = replace(rules, points=option["points"])
        _require_open(db, rules, on, effective)
        nth = 1
        if row["happens"] == "each":
            taps = day_taps(db, task_id, on)
            if taps and resting(taps[-1], now):
                raise RuleError("Already tapped.")
            nth = db.execute("SELECT COALESCE(MAX(nth), 0) + 1 FROM completions WHERE task_id = ? AND on_date = ?",
                             (task_id, on.isoformat())).fetchone()[0]
        before = None
        if option_id is not None:
            before = db.execute("UPDATE completions SET status = 'rejected', decided_at = ?, decided_by = 'system' "
                                "WHERE task_id = ? AND on_date = ? AND status = 'pending' AND option_id IS NOT ? RETURNING id",
                                (to_utc(now), task_id, on.isoformat(), option_id)).fetchone()
        elif db.execute("SELECT 1 FROM completions WHERE task_id = ? AND on_date = ? AND status = 'rejected' "
                        "AND decided_by = 'system' AND decided_at > ?",
                        (task_id, on.isoformat(), to_utc(now - DOUBLE_TAP))).fetchone():
            raise RuleError("That was just taken back.")
        tapped = tap(db, row["child_id"], "task_id", task_id, on, rules.value_at(on, effective),
                     not row["requires_approval"], now, option_id, nth)
        if before:  # the extras stay with the new choice
            _copy_extras(db, before["id"], tapped)
            db.execute("UPDATE completions SET value = value + (SELECT COALESCE(SUM(points), 0) FROM completion_extras "
                       "WHERE completion_id = :id AND granted = 1) WHERE id = :id", {"id": tapped})
        return tapped


def day_taps(db, task_id: int, on: date) -> list[sqlite3.Row]:
    """The taps of a job that is tapped each time it happens, without those taken or sent back."""
    return db.execute("SELECT * FROM completions WHERE task_id = ? AND on_date = ? AND status <> 'rejected' ORDER BY nth",
                      (task_id, on.isoformat())).fetchall()


def resting(tap, now: datetime) -> bool:
    return now - from_utc(tap["created_at"], now) < REST


def tap_extra(db, task_id: int, extra_id: int, wanted: bool, on: date, now: datetime) -> int:
    """Add an extra to a job that waits for a parent, or take it off. Also after the job's due time, because a
    meal can be over before the plate is cleared. As with a new choice, a parent's older page no longer counts."""
    with write(db):
        _tap_time(on, now)
        waiting = db.execute("SELECT id FROM completions WHERE task_id = ? AND on_date = ? AND status = 'pending'",
                             (task_id, on.isoformat())).fetchone()
        extra = next((e for e in task_extras(db, task_id) if e["id"] == extra_id), None)
        if waiting is None or extra is None:
            raise RuleError("An extra needs a job that waits for a parent.")
        there = next((e for e in tapped_extras(db, waiting["id"]) if e["id"] == extra_id), None)
        if wanted == (there is not None):
            raise RuleError("Already tapped.")
        if there and now - from_utc(there["tapped_at"], now) < DOUBLE_TAP:
            raise RuleError("That was a double tap.")
        _decide(db, waiting["id"], "rejected", now, "child")
        tapped = _copy_tap(db, waiting["id"])
        if wanted:
            _add_extra(db, tapped, extra, now)
        else:
            db.execute("DELETE FROM completion_extras WHERE completion_id = ? AND extra_id = ?", (tapped, extra_id))
            _change_value(db, tapped, -there["worth"] * there["granted"])
        return tapped


def _copy_tap(db, completion_id: int) -> int:
    """The same tap once more, waiting for a parent."""
    copy = db.execute("INSERT INTO completions (child_id, task_id, claim_id, on_date, value, created_at, option_id, nth) "
                      "SELECT child_id, task_id, claim_id, on_date, value, created_at, option_id, nth FROM completions WHERE id = ?",
                      (completion_id,)).lastrowid
    _copy_extras(db, completion_id, copy)
    return copy


def _copy_extras(db, from_id: int, to_id: int) -> None:
    db.execute("INSERT INTO completion_extras SELECT ?, extra_id, points, granted, tapped_at FROM completion_extras "
               "WHERE completion_id = ?", (to_id, from_id))


def _add_extra(db, completion_id: int, extra, now: datetime) -> None:
    db.execute("INSERT INTO completion_extras (completion_id, extra_id, points, tapped_at) VALUES (?, ?, ?, ?)",
               (completion_id, extra["id"], extra["points"], to_utc(now)))
    _change_value(db, completion_id, extra["points"])


def _change_value(db, completion_id: int, by: int) -> None:
    db.execute("UPDATE completions SET value = value + ? WHERE id = ?", (by, completion_id))


def take_back_tap(db, completion_id: int, now: datetime) -> None:
    """A child undoes a tap by mistake. Only while it waits for a parent and the job could be tapped again:
    after the due time it would be lost, so then a parent decides."""
    with write(db):
        row = _completion(db, completion_id)
        if row["task_id"]:
            task = db.execute("SELECT * FROM tasks WHERE id = ?", (row["task_id"],)).fetchone()
            on = date.fromisoformat(row["on_date"])
            _require_open(db, task_rules(task), on, _tap_time(on, now))
        elif not row["claim_id"]:
            raise RuleError("Only a job or a quest can be taken back.")
        elif (ends := quest_end(row, now)) and ends <= _naive(now - GRACE):
            raise RuleError("The time for this is over.")
        if row["option_id"] is None and not (row["task_id"] and task_extras(db, row["task_id"])) and now - from_utc(row["created_at"], now) < DOUBLE_TAP:
            raise RuleError("That was a double tap.")
        _decide(db, completion_id, "rejected", now, "child")


def tap_step(db, step_id: int, child_id: int, on: date, now: datetime) -> int:
    with write(db):
        effective = _tap_time(on, now)
        step = db.execute("SELECT * FROM routine_steps WHERE id = ? AND active = 1", (step_id,)).fetchone()
        routine = step and next((r for r in scheduled_routines(db, on, child_id)
                                 if r["id"] == step["routine_id"]), None)
        if not routine or shows_later(routine, on, now) and not routine["begun"]:
            raise RuleError("That step is not on today's board.")
        _require_open(db, routine_rules(routine), on, effective)
        return tap(db, child_id, "step_id", step_id, on, step["points"], routine["auto_approve"], now)


def tap(db, child_id, column, item_id, on, value, auto, now, option_id=None, nth=1) -> int:
    """Write a tap down, inside the caller's transaction. Without approval it pays at once."""
    cursor = db.execute(
        f"INSERT INTO completions (child_id, {column}, on_date, value, created_at, option_id, nth) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
        (child_id, item_id, on.isoformat(), value, to_utc(now), option_id, nth))
    if not cursor.rowcount:
        raise RuleError("Already tapped.")
    if auto:
        _approve(db, _completion(db, cursor.lastrowid), now, "child")
    return cursor.lastrowid


# Parent decisions on a tap -------------------------------------------------------

def _completion(db, completion_id: int) -> sqlite3.Row:
    row = db.execute(
        """SELECT c.*, k.name, COALESCE(t.title || COALESCE(': ' || o.title, ''), s.title) || COALESCE(
                    (SELECT group_concat(' + ' || title, '') FROM
                       (SELECT e.title FROM completion_extras x JOIN task_extras e ON e.id = x.extra_id
                        WHERE x.completion_id = c.id AND x.granted = 1 ORDER BY e.sort, e.id)), '') AS title, s.routine_id,
                  t.expires_at, t.due_time, q.on_date AS day
           FROM completions c JOIN children k ON k.id = c.child_id
           LEFT JOIN quest_claims q ON q.id = c.claim_id
           LEFT JOIN tasks t ON t.id = COALESCE(c.task_id, q.quest_id)
           LEFT JOIN task_options o ON o.id = c.option_id
           LEFT JOIN routine_steps s ON s.id = c.step_id
           WHERE c.id = ? AND c.status = 'pending'""", (completion_id,)).fetchone()
    if row is None:
        raise RuleError("That one was already decided or changed.")
    return row


def approve(db, completion_id: int, now: datetime, extras: list[int] | None = None) -> sqlite3.Row:
    """Returns the tap, with the child's name and the job's title.

    extras: the ones the parent grants, also when the child did not tap them. None leaves them as tapped."""
    with write(db):
        row = _completion(db, completion_id)
        if extras is not None:
            _grant_extras(db, row, extras, now)
            row = _completion(db, completion_id)
        _approve(db, row, now, "parent")
        _take_kept_stars(db, row, now)
    return row


def _grant_extras(db, tap, granted: list[int], now: datetime) -> None:
    tapped = tapped_extras(db, tap["id"])
    for extra in tapped:
        grant = int(extra["id"] in granted)
        db.execute("UPDATE completion_extras SET granted = ? WHERE completion_id = ? AND extra_id = ?",
                   (grant, tap["id"], extra["id"]))
        _change_value(db, tap["id"], (grant - extra["granted"]) * extra["worth"])
    known = {e["id"] for e in tapped}
    for extra in task_extras(db, tap["task_id"]) if tap["task_id"] else ():
        if extra["id"] in granted and extra["id"] not in known:
            _add_extra(db, tap["id"], extra, now)


def reject(db, completion_id: int, now: datetime) -> None:
    """Discard the tap. The job opens again, or is missed if its time is up."""
    with write(db):
        row = _completion(db, completion_id)
        _decide(db, completion_id, "rejected", now, "parent")
        if row["task_id"]:
            task = db.execute("SELECT * FROM tasks WHERE id = ?", (row["task_id"],)).fetchone()
            on = date.fromisoformat(row["on_date"])
            if fits_day(db, task, task["child_id"], on) and _naive(now - GRACE) >= closes_at(db, task_rules(task), on):
                _record_miss(db, task["id"], on, now)


def undo_approval(db, completion_id: int, now: datetime) -> tuple[int, int]:
    """Take the stars back and put the tap in front of the parents again, with the value it had.

    The stars leave the family goal in full. The balance loses at most what the child still has.
    Returns the stars paid and the stars taken back."""
    with write(db):
        row = db.execute("SELECT * FROM completions WHERE id = ? AND status = 'approved' AND step_id IS NULL",
                         (completion_id,)).fetchone()
        if row is None:
            raise RuleError("That one was already undone.")
        _decide(db, completion_id, "rejected", now, "parent")
        _copy_tap(db, completion_id)  # a copy, because the ledger pays each tap only once
        return _cancel(db, _entry(db, "completion", completion_id), now)


def _take_kept_stars(db, tap, now) -> None:
    """When an undone approval is given again, the child has the stars that were already spent by then.
    Only for the same tap: a child who does the job again gets all the stars on the tile."""
    kept, undo_id = db.execute(
        """SELECT COALESCE(SUM(l.delta + u.delta + COALESCE(again.delta, 0)), 0), MAX(u.id)
           FROM completions c JOIN ledger l ON l.ref_type = 'completion' AND l.ref_id = c.id
           JOIN ledger u ON u.ref_type = 'ledger' AND u.ref_id = l.id
           LEFT JOIN ledger again ON again.ref_type = 'ledger' AND again.ref_id = u.id
           WHERE c.status = 'rejected' AND c.child_id = :child_id AND c.task_id IS :task_id AND c.claim_id IS :claim_id
             AND c.on_date = :on_date AND c.created_at = :created_at""", dict(tap)).fetchone()
    kept = min(kept, balance(db, tap["child_id"]))  # with fewer extras this time, it can be more than was paid now
    if kept:
        _post(db, tap["child_id"], -kept, "adjustment", f"Kept from before: {tap['title']}", "ledger", undo_id,
              tap["on_date"], now, "system")


def _decide(db, completion_id, status, now, by) -> None:
    db.execute("UPDATE completions SET status = ?, decided_at = ?, decided_by = ? WHERE id = ?",
               (status, to_utc(now), "parent" if by == "parent" else "system", completion_id))


def _approve(db, row, now, by) -> None:
    _decide(db, row["id"], "approved", now, by)
    _post(db, row["child_id"], row["value"], "quest" if row["claim_id"] else "earn", row["title"], "completion", row["id"],
          row["on_date"], now, by)
    if row["routine_id"]:
        _pay_routine_bonus(db, row["routine_id"], row["child_id"], date.fromisoformat(row["on_date"]), now)


def _post(db, child_id, delta, kind, reason, ref_type, ref_id, on, now, by) -> None:
    if delta:
        db.execute(
            "INSERT INTO ledger (child_id, delta, kind, reason, ref_type, ref_id, on_date, created_at, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (child_id, delta, kind, reason, ref_type, ref_id, on, to_utc(now), by))


def _pay_routine_bonus(db, routine_id, child_id, on: date, now) -> None:
    """Pay once, when every step is approved. The tap times decide, not the approvals."""
    steps = db.execute(
        """SELECT c.created_at FROM routine_steps s
           LEFT JOIN completions c ON c.step_id = s.id AND c.child_id = ? AND c.on_date = ?
                AND c.status = 'approved'
           WHERE s.routine_id = ? AND s.active = 1""",
        (child_id, on.isoformat(), routine_id)).fetchall()
    if any(s["created_at"] is None for s in steps):
        return
    routine = db.execute("SELECT * FROM routines WHERE id = ?", (routine_id,)).fetchone()
    taps = [_naive(from_utc(s["created_at"], now) - GRACE) for s in steps]
    _post(db, child_id, routine_rules(routine).bonus_for(on, taps), "bonus",
          f"{routine['title']}: all steps in time", "routine", routine_id, on.isoformat(), now, "system")


# Misses ----------------------------------------------------------------------------

def sweep(db, now: datetime) -> None:
    """Record jobs whose time ran out, and start the next goal week. Runs on every request.

    Writes only when there is something to record, so an idle board leaves the disk alone.
    """
    if _newly_missed(db, now) or _goals_to_repeat(db, now):
        with write(db):
            for _, task_id, on in _newly_missed(db, now):  # again, now that we hold the lock
                _record_miss(db, task_id, on, now)
            set_setting(db, "swept_until", to_utc(now - GRACE))
            while goals := _goals_to_repeat(db, now):  # again, if several weeks have passed
                for goal in goals:
                    _repeat_goal(db, goal)


def _newly_missed(db, now) -> list[tuple[datetime, int, date]]:
    """(deadline, task, date) between the last sweep and now, oldest first."""
    cutoff = now - GRACE
    since = from_utc(get_setting(db, "swept_until"), now)
    missed = []
    on = since.date() - timedelta(days=1)  # a midnight deadline belongs to the day before
    while on <= cutoff.date():
        if not is_skip_day(db, on):
            for row in (t for t in scheduled_tasks(db, on) if not t["happens"]):
                deadline = task_rules(row).closes_at(on).replace(tzinfo=now.tzinfo)
                if since < deadline <= cutoff and deadline > from_utc(row["active_from"], now):
                    missed.append((deadline, row["id"], on))
        on += timedelta(days=1)
    return sorted(missed)


def _record_miss(db, task_id: int, on: date, now: datetime) -> None:
    """Nothing happens on a skip day, after a tap, for a job that cannot be missed, or when the miss is already there."""
    cursor = db.execute(
        """INSERT INTO misses (task_id, child_id, on_date, penalty, missed_at)
           SELECT t.id, t.child_id, :on, t.miss_penalty, :now FROM tasks t
           WHERE t.id = :task AND t.kind <> 'quest' AND t.happens IS NULL
             AND NOT EXISTS (SELECT 1 FROM skip_days WHERE on_date = :on)
             AND NOT EXISTS (SELECT 1 FROM completions c
                             WHERE c.task_id = t.id AND c.on_date = :on AND c.status <> 'rejected')
           ON CONFLICT (task_id, on_date) DO NOTHING""",
        {"task": task_id, "on": on.isoformat(), "now": to_utc(now)})
    if cursor.rowcount:
        miss = db.execute("SELECT m.*, t.title FROM misses m JOIN tasks t ON t.id = m.task_id "
                          "WHERE m.id = ?", (cursor.lastrowid,)).fetchone()
        take = min(miss["penalty"], balance(db, miss["child_id"]))
        _post(db, miss["child_id"], -take, "penalty", f"Missed: {miss['title']}", "miss", miss["id"],
              miss["on_date"], now, "system")


def forgive(db, miss_id: int, now: datetime) -> None:
    """Give back the stars that were actually taken. The job stays closed."""
    with write(db):
        _forgive(db, miss_id, now)


def _forgive(db, miss_id, now) -> None:
    cursor = db.execute("UPDATE misses SET forgiven_at = ? WHERE id = ? AND forgiven_at IS NULL",
                        (to_utc(now), miss_id))
    if not cursor.rowcount:
        raise RuleError("That one was already forgiven.")
    taken = db.execute("SELECT * FROM ledger WHERE ref_type = 'miss' AND ref_id = ? AND delta < 0",
                       (miss_id,)).fetchone()
    if taken:
        _post(db, taken["child_id"], -taken["delta"], "penalty", taken["reason"].replace("Missed", "Forgiven", 1),
              "miss", miss_id, taken["on_date"], now, "parent")


def add_skip_day(db, on: date, reason: str, now: datetime) -> None:
    """No misses that day. Any that were already recorded are forgiven."""
    with write(db):
        db.execute("INSERT INTO skip_days (on_date, reason, created_at) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                   (on.isoformat(), reason or None, to_utc(now)))
        for miss in db.execute("SELECT id FROM misses WHERE on_date = ? AND forgiven_at IS NULL",
                               (on.isoformat(),)).fetchall():
            _forgive(db, miss["id"], now)


def remove_skip_day(db, on: date, now: datetime) -> None:
    """The day counts again: the next sweep looks at its deadlines once more."""
    with write(db):
        db.execute("DELETE FROM skip_days WHERE on_date = ?", (on.isoformat(),))
        start = to_utc(datetime.combine(on, time(), now.tzinfo))
        if start < get_setting(db, "swept_until"):
            set_setting(db, "swept_until", start)


# Kinds of day ------------------------------------------------------------------------

def save_week(db, week: dict[int, dict[int, str]], now: datetime) -> None:
    """The usual week: for each child, weekday -> school or daycare. Other weekdays are home days."""
    with write(db):
        for child_id, days in week.items():
            db.execute("DELETE FROM child_week WHERE child_id = ?", (child_id,))
            db.executemany("INSERT INTO child_week (child_id, weekday, day_type) VALUES (?, ?, ?)",
                           [(child_id, weekday, kind) for weekday, kind in days.items()])
            _day_type_changed(db, child_id, now.date(), now.date(), now)


def change_days(db, child_ids: list[int], first: date, last: date, kind: str, now: datetime) -> None:
    """Another kind of day than usual, from first to last."""
    if not child_ids:
        raise RuleError("Choose at least one child.")
    if last < first:
        raise RuleError("The last day is before the first day.")
    with write(db):
        for child_id in child_ids:
            db.execute("INSERT INTO day_changes (child_id, first_on, last_on, day_type) VALUES (?, ?, ?, ?)",
                       (child_id, first.isoformat(), last.isoformat(), kind))
            _day_type_changed(db, child_id, first, last, now)


def remove_day_changes(db, change_ids: list[int], now: datetime) -> None:
    with write(db):
        for change_id in change_ids:
            row = db.execute("DELETE FROM day_changes WHERE id = ? RETURNING *", (change_id,)).fetchone()
            if row:
                _day_type_changed(db, row["child_id"], date.fromisoformat(row["first_on"]),
                                  date.fromisoformat(row["last_on"]), now)


def _day_type_changed(db, child_id: int, first: date, last: date, now: datetime) -> None:
    """Forgive misses of jobs that no longer belong to their day. Jobs that now do are not missed
    for a deadline that has already passed: the caller has swept up to here."""
    for row in db.execute("SELECT m.id AS miss_id, m.on_date, t.* FROM misses m JOIN tasks t ON t.id = m.task_id "
                          "WHERE m.child_id = ? AND m.on_date BETWEEN ? AND ? AND m.forgiven_at IS NULL",
                          (child_id, first.isoformat(), last.isoformat())).fetchall():
        if not fits_day(db, row, child_id, date.fromisoformat(row["on_date"])):
            _forgive(db, row["miss_id"], now)
    set_setting(db, "swept_until", to_utc(now - GRACE))


# Manual points ---------------------------------------------------------------------

def adjust(db, child_id: int, delta: int, reason: str, now: datetime) -> int:
    """Add or deduct stars by hand. Returns what was posted, which stops a balance at 0."""
    reason = reason.strip()
    if not reason:
        raise RuleError("Please give a reason.")
    if not delta:
        raise RuleError("Choose how many stars to add or take away.")
    with write(db):
        if delta < 0:
            delta = -min(-delta, balance(db, child_id))
            if not delta:
                raise RuleError("There are no stars to take away.")
        _post(db, child_id, delta, "adjustment", reason, None, None, now.date().isoformat(), now, "parent")
    return delta


def undo_adjustment(db, ledger_id: int, now: datetime) -> None:
    """Take back a manual entry, once. An award leaves the family goal in full; the balance
    loses at most what the child still has."""
    with write(db):
        row = db.execute("SELECT * FROM ledger WHERE id = ? AND kind = 'adjustment' AND ref_type IS NULL",
                         (ledger_id,)).fetchone()
        if row is None or db.execute("SELECT 1 FROM ledger WHERE ref_type = 'ledger' AND ref_id = ?",
                                     (ledger_id,)).fetchone():
            raise RuleError("That entry cannot be undone.")
        _cancel(db, row, now)


def _entry(db, ref_type: str, ref_id: int) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM ledger WHERE ref_type = ? AND ref_id = ?", (ref_type, ref_id)).fetchone()


def _cancel(db, row, now) -> tuple[int, int]:
    """The line that undoes a ledger line. Returns the stars that line gave, and the stars now taken back."""
    if row is None:  # a job worth 0 stars has no line
        return 0, 0
    give = max(-row["delta"], -balance(db, row["child_id"]))
    # Not _post(): a 0 row is kept here, because it is what marks the entry as undone.
    db.execute(
        "INSERT INTO ledger (child_id, delta, kind, reason, ref_type, ref_id, on_date, created_at, created_by) "
        "VALUES (?, ?, 'adjustment', ?, 'ledger', ?, ?, ?, 'parent')",
        (row["child_id"], give, f"Undone: {row['reason']}", row["id"], row["on_date"], to_utc(now)))
    return row["delta"], -give


# Rewards -----------------------------------------------------------------------------

def available(db, child_id: int) -> int:
    """Stars not already held by an open reward request."""
    held = db.execute("SELECT COALESCE(SUM(cost), 0) FROM redemptions WHERE child_id = ? AND status = 'pending'",
                      (child_id,)).fetchone()[0]
    return balance(db, child_id) - held


def request_reward(db, reward_id: int, child_id: int, now: datetime) -> None:
    with write(db):
        reward = db.execute("SELECT * FROM rewards WHERE id = ? AND active = 1", (reward_id,)).fetchone()
        child = db.execute("SELECT 1 FROM children WHERE id = ? AND active = 1", (child_id,)).fetchone()
        if not reward or not child:
            raise RuleError("That reward is no longer on the shelf.")
        if available(db, child_id) < reward["cost"]:
            raise RuleError("Not enough stars yet.")
        db.execute("INSERT INTO redemptions (child_id, reward_id, cost, requested_at) VALUES (?, ?, ?, ?) "
                   "ON CONFLICT DO NOTHING", (child_id, reward_id, reward["cost"], to_utc(now)))


def take_back_request(db, reward_id: int, child_id: int, now: datetime) -> None:
    """A child no longer wants a reward that still waits for a parent."""
    db.execute("UPDATE redemptions SET status = 'declined', decided_at = ? "
               "WHERE reward_id = ? AND child_id = ? AND status = 'pending'", (to_utc(now), reward_id, child_id))


def decide_reward(db, redemption_id: int, approved: bool, now: datetime) -> sqlite3.Row:
    """Returns the request, with the child's name and the reward's title."""
    with write(db):
        row = db.execute(
            "SELECT d.*, r.title, k.name FROM redemptions d JOIN rewards r ON r.id = d.reward_id "
            "JOIN children k ON k.id = d.child_id "
            "WHERE d.id = ? AND d.status = 'pending'", (redemption_id,)).fetchone()
        if row is None:
            raise RuleError("That one was already decided.")
        if approved:
            if balance(db, row["child_id"]) < row["cost"]:
                raise RuleError("There are no longer enough stars for that.")
            _post(db, row["child_id"], -row["cost"], "reward", row["title"], "redemption", redemption_id,
                  now.date().isoformat(), now, "parent")
        db.execute("UPDATE redemptions SET status = ?, decided_at = ? WHERE id = ?",
                   ("approved" if approved else "declined", to_utc(now), redemption_id))
    return row


def undo_reward(db, redemption_id: int, now: datetime) -> None:
    """Give the stars back and let the request wait again, unless the child has already asked anew."""
    with write(db):
        cursor = db.execute("UPDATE redemptions SET status = 'declined', decided_at = ? WHERE id = ? AND status = 'approved'",
                            (to_utc(now), redemption_id))
        if not cursor.rowcount:
            raise RuleError("That one was already undone.")
        db.execute("INSERT INTO redemptions (child_id, reward_id, cost, requested_at, note) "
                   "SELECT child_id, reward_id, cost, requested_at, note FROM redemptions WHERE id = ? "
                   "ON CONFLICT DO NOTHING", (redemption_id,))
        _cancel(db, _entry(db, "redemption", redemption_id), now)


# Totals ------------------------------------------------------------------------------

def balance(db, child_id: int) -> int:
    return db.execute("SELECT COALESCE(SUM(delta), 0) FROM ledger WHERE child_id = ?", (child_id,)).fetchone()[0]


def week_start(on: date, first_weekday: int) -> date:
    return on - timedelta(days=(on.weekday() - first_weekday) % 7)


def week_stars(db, child_id: int, now: datetime) -> int:
    """Stars earned this week. Manual points and deductions are left out."""
    start = week_start(now.date(), int(get_setting(db, "week_start", "5")))
    return db.execute(
        "SELECT COALESCE(SUM(delta), 0) FROM ledger l WHERE child_id = ? AND on_date >= ? "
        f"AND kind IN ('earn','bonus','quest') AND {NOT_UNDONE}", (child_id, start.isoformat())).fetchone()[0]


# Family goal ---------------------------------------------------------------------------

def running_goals(db, now: datetime) -> list[sqlite3.Row]:
    """Today's goals, the one that ends first at the top. Every star counts toward each of them."""
    return db.execute("SELECT * FROM family_goals WHERE active = 1 AND ? BETWEEN starts_on AND ends_on "
                      "ORDER BY ends_on, id", (now.date().isoformat(),)).fetchall()


def ended_goals(db, now: datetime) -> list[sqlite3.Row]:
    """Goals that ended in the last 7 days, the latest first."""
    today = now.date()
    return db.execute("SELECT * FROM family_goals WHERE active = 1 AND ends_on >= ? AND ends_on < ? "
                      "ORDER BY ends_on DESC, id", ((today - timedelta(days=7)).isoformat(), today.isoformat())).fetchall()


def goal_tiers(goal) -> list[dict]:
    """What the stars bring, lowest first: the goal itself, then its extra tiers."""
    return [{"title": goal["title"], "icon": goal["icon"], "target": goal["target"]}, *json.loads(goal["tiers"])]


def goal_shares(db, goal, up_to: int | None = None) -> dict[int, int]:
    """What each child brought, by id: jobs and manual awards less missed jobs. Spending and manual
    deductions are not counted, and whatever was undone does not count at all. up_to: only as far as that ledger line."""
    return dict(tuple(row) for row in db.execute(
        f"""SELECT l.child_id, SUM(l.delta) FROM ledger l
           WHERE l.on_date BETWEEN ? AND ? AND {NOT_UNDONE}
             AND (l.kind IN ('earn','bonus','quest','penalty')
                  OR (l.kind = 'adjustment' AND l.delta > 0 AND l.ref_type IS NULL))
             AND (? IS NULL OR l.id <= ?)
           GROUP BY l.child_id""", (goal["starts_on"], goal["ends_on"], up_to, up_to)))


def goal_progress(db, goal, up_to: int | None = None) -> int:
    """All children together."""
    return max(0, sum(goal_shares(db, goal, up_to).values()))


def last_line(db) -> int:
    """The newest line of the ledger."""
    return db.execute("SELECT COALESCE(MAX(id), 0) FROM ledger").fetchone()[0]


def stars_since(db, line: int) -> list[sqlite3.Row]:
    """The stars that came in after a line of the ledger. What was undone since is left out."""
    return db.execute(f"SELECT l.* FROM ledger l WHERE l.id > ? AND l.delta > 0 AND l.kind <> 'reward' "
                      f"AND l.ref_type IS NOT 'ledger' AND {NOT_UNDONE}", (line,)).fetchall()


def _goals_to_repeat(db, now) -> list[sqlite3.Row]:
    return db.execute("SELECT * FROM family_goals WHERE active = 1 AND repeats_weekly = 1 AND ends_on < ?",
                      (now.date().isoformat(),)).fetchall()


def _repeat_goal(db, goal) -> None:
    db.execute(
        """INSERT INTO family_goals (title, icon, target, tiers, starts_on, ends_on, reward_text, repeats_weekly)
           VALUES (?, ?, ?, ?, date(?, '+7 days'), date(?, '+7 days'), ?, 1)""",
        (goal["title"], goal["icon"], goal["target"], goal["tiers"], goal["starts_on"], goal["ends_on"],
         goal["reward_text"]))
    db.execute("UPDATE family_goals SET repeats_weekly = 0 WHERE id = ?", (goal["id"],))
