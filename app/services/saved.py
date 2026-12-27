"""Saved jobs: a parent puts one on the board when it is needed, such as clearing the table.

On the board it is an ordinary one-time job for each chosen child, or a quest for whoever takes it first.
"""

from datetime import datetime, time, timedelta

from ..db import write
from . import rules
from .rules import GRACE, RuleError, from_utc, to_utc


def jobs(db) -> list:
    return db.execute("SELECT * FROM saved_jobs WHERE active = 1 ORDER BY id").fetchall()


def on_board(db, now: datetime) -> list[dict]:
    """Saved jobs that are on the board and not done yet. name: the child it is for, or who took the quest."""
    rows = db.execute(
        """SELECT t.*, COALESCE(k.name, taker.name) AS name FROM tasks t LEFT JOIN children k ON k.id = t.child_id
           LEFT JOIN quest_claims q ON q.quest_id = t.id AND q.released_at IS NULL LEFT JOIN children taker ON taker.id = q.child_id
           WHERE t.saved_job_id IS NOT NULL AND t.active = 1 AND (t.kind = 'quest' OR t.due_date = :today AND k.active = 1)
             AND NOT EXISTS (SELECT 1 FROM completions c WHERE (c.task_id = t.id OR c.claim_id = q.id) AND c.status <> 'rejected')
             AND NOT EXISTS (SELECT 1 FROM misses m WHERE m.task_id = t.id)
           ORDER BY t.id""", {"today": now.date().isoformat()}).fetchall()
    local, shown = (now - GRACE).replace(tzinfo=None), []
    for row in rows:
        ends = (from_utc(row["expires_at"], now).replace(tzinfo=None) if row["kind"] == "quest"
                else rules.closes_at(db, rules.task_rules(row), now.date()))
        if ends > local:
            shown.append(dict(row, ends=ends))
    return shown


def put_up(db, job_id: int, child_ids: list[int], now: datetime) -> tuple[str, list[int]]:
    """For each chosen child, or without one as a quest. A child who still has this job does not get it twice.
    Returns what happened, for the parent, and the new jobs."""
    with write(db):
        job = db.execute("SELECT * FROM saved_jobs WHERE id = ? AND active = 1", (job_id,)).fetchone()
        if job is None:
            raise RuleError("That job is no longer in the list.")
        kids = [k for k in db.execute("SELECT * FROM children WHERE active = 1 ORDER BY sort, id") if k["id"] in child_ids]
        if child_ids and not kids:
            raise RuleError("Choose the children again.")
        there = {t["child_id"] for t in on_board(db, now) if t["saved_job_id"] == job_id}  # None: as a quest
        targets = [k for k in kids if k["id"] not in there] if kids else [None] if None not in there else []
        if not targets:
            raise RuleError(f"{job['title']} is already on the board.")
        midnight = datetime.combine(now.date() + timedelta(days=1), time(), now.tzinfo)
        # Rounded up to a whole minute, because the board shows no seconds.
        ends = min(midnight, now.replace(second=0, microsecond=0) + timedelta(minutes=job["minutes"] + (now.second > 0))
                   ) if job["minutes"] else midnight
        row = {"title": job["title"], "icon": job["icon"], "points": job["points"], "saved_job_id": job_id, "active_from": to_utc(now)}
        added = []
        for kid in targets:
            values = row | ({"kind": "oneoff", "child_id": kid["id"], "due_date": now.date().isoformat(),
                             "due_time": f"{ends:%H:%M}" if ends < midnight else None} if kid else
                            {"kind": "quest", "category": job["category"], "expires_at": to_utc(ends)})
            added.append(db.execute(f"INSERT INTO tasks ({', '.join(values)}) VALUES ({', '.join(':' + c for c in values)})",
                                    values).lastrowid)
    who = f"for {' and '.join(k['name'] for k in targets)}" if kids else "for whoever takes it first"
    return f"On the board {who}: {job['title']}", added


def take_off(db, task_ids: list[int], now: datetime) -> None:
    """Only while nobody has done it: what a child tapped is approved or sent back instead."""
    with write(db):
        open_ids = {t["id"] for t in on_board(db, now)} & set(task_ids)
        if not open_ids:
            raise RuleError("That job is already done or over.")
        db.executemany("UPDATE tasks SET active = 0 WHERE id = ?", [(i,) for i in open_ids])
