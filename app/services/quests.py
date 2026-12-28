"""Quests: extra jobs any child may take. Leaving one or letting it expire never costs anything.

A quest that is done stays with the child who did it, so it leaves the board. To offer it again, a parent copies it.
A quest with weekdays (task_days) is offered anew on each of them, from from_time until due_time: each claim is for one day.
Like jobs, quests run one GRACE behind the clock.
"""

import sqlite3
from datetime import date, datetime

from ..db import get_setting, set_setting, write
from . import rules
from .rules import GRACE, RuleError, from_utc, to_utc

FIRST_BADGES = (("🏅", "Helper", "helper"), ("📚", "Reader", "reader"), ("🌱", "Nature", "nature"),
                ("🎨", "Artist", "artist"), ("🐶", "Animal friend", "animals"))
REPEATS = "EXISTS (SELECT 1 FROM task_days d WHERE d.task_id = t.id)"
# The day a claim on quest t has to be for right now: NULL when the quest is offered only once.
DAY = f"CASE WHEN {REPEATS} THEN :on END"
# Quest t can be seen on the board: switched on, not past its last day, and not over for today.
RUNNING = f"""t.kind = 'quest' AND t.active = 1 AND (t.expires_at IS NULL OR t.expires_at > :now)
  AND (NOT {REPEATS} OR (t.due_time IS NULL OR t.due_time > :clock) AND (t.from_time IS NULL OR t.from_time <= :begun)
       AND EXISTS (SELECT 1 FROM task_days d WHERE d.task_id = t.id AND d.weekday = :weekday))"""


def moment(now: datetime) -> dict:
    """What DAY and RUNNING need to know, one GRACE behind the clock. Only the start of a quest is on the minute."""
    local = now - GRACE
    begun = f"{now:%H:%M}" if now.date() == local.date() else "24:00"
    return {"now": to_utc(local), "on": local.date().isoformat(), "weekday": local.weekday(), "clock": f"{local:%H:%M}", "begun": begun}


def add_first_badges(db) -> None:
    """Once per database, so badges a parent removes stay away."""
    if get_setting(db, "first_badges") is None:
        with write(db):
            db.executemany("INSERT INTO badges (icon, name, category, threshold) VALUES (?, ?, ?, 5)", FIRST_BADGES)
            set_setting(db, "first_badges", "added")


def on_board(db, now: datetime) -> list[dict]:
    """Quests to take, and those that someone is doing. First what a parent just put up, then what is over soonest today. takers: who has it, done or not."""
    shown = []
    for row in db.execute(f"SELECT t.*, {DAY} AS day FROM tasks t WHERE {RUNNING} ORDER BY t.saved_job_id IS NULL, t.due_time IS NULL, t.due_time, t.sort, t.id", moment(now)):
        takers = _takers(db, row)
        doing = [t for t in takers if not t["done"]]
        is_open = len(takers) < row["max_takers"] and bool(_free(db, takers))
        if is_open or doing:
            shown.append(dict(row, icon=row["icon"] or "⭐", open=is_open, doing=doing, until=rules.quest_end(row, now)))
    return shown


def _takers(db, quest) -> list[sqlite3.Row]:
    return db.execute(
        """SELECT k.*, EXISTS (SELECT 1 FROM completions c WHERE c.claim_id = q.id AND c.status = 'approved') AS done
           FROM quest_claims q JOIN children k ON k.id = q.child_id AND k.active = 1
           WHERE q.quest_id = ? AND q.on_date IS ? AND q.released_at IS NULL ORDER BY q.id""", (quest["id"], quest["day"])).fetchall()


def _free(db, takers) -> list[sqlite3.Row]:
    """Children who can still take it."""
    taken = {t["id"] for t in takers}
    return [k for k in db.execute("SELECT * FROM children WHERE active = 1 ORDER BY sort, id") if k["id"] not in taken]


def open_quest(db, quest_id: int, now: datetime) -> dict | None:
    """A quest that can be taken now, with the children who can."""
    quest = next((q for q in on_board(db, now) if q["id"] == quest_id and q["open"]), None)
    return quest and dict(quest, free=_free(db, _takers(db, quest)))


def claims(db, child_id: int, now: datetime) -> list[sqlite3.Row]:
    """The quests a child is doing, and those that were done or approved today."""
    today = now.date()
    rows = db.execute(
        f"""SELECT q.id AS claim_id, q.on_date AS day, t.*, c.status, c.id AS tap_id, c.value, c.created_at AS tapped_at, c.decided_at
            FROM quest_claims q JOIN tasks t ON t.id = q.quest_id
            LEFT JOIN completions c ON c.claim_id = q.id AND c.status <> 'rejected'
            WHERE q.child_id = :child AND q.released_at IS NULL AND (c.id IS NOT NULL OR ({RUNNING} AND q.on_date IS {DAY}))
            ORDER BY q.id""", moment(now) | {"child": child_id}).fetchall()
    return [r for r in rows if r["status"] != "approved" or from_utc(r["decided_at"], now).date() == today]


def take(db, quest_id: int, child_id: int, now: datetime) -> int:
    """The first tap wins. Returns the claim id."""
    with write(db):
        quest = open_quest(db, quest_id, now)
        if quest is None:
            raise RuleError("Somebody else has that quest.")
        if child_id not in [k["id"] for k in quest["free"]]:
            raise RuleError("That child cannot take this quest.")
        return db.execute("INSERT INTO quest_claims (quest_id, child_id, claimed_at, on_date) VALUES (?, ?, ?, ?)",
                          (quest_id, child_id, to_utc(now), quest["day"])).lastrowid


def _unfinished(db, claim_id: int, now) -> sqlite3.Row:
    row = db.execute(
        f"""SELECT t.*, q.child_id AS taker, q.on_date AS day FROM quest_claims q JOIN tasks t ON t.id = q.quest_id
            JOIN children k ON k.id = q.child_id AND k.active = 1
            WHERE q.id = :claim AND q.released_at IS NULL AND {RUNNING} AND q.on_date IS {DAY}
              AND NOT EXISTS (SELECT 1 FROM completions c WHERE c.claim_id = q.id AND c.status <> 'rejected')""",
        moment(now) | {"claim": claim_id}).fetchone()
    if row is None:
        raise RuleError("That quest is done or over.")
    return row


def finish(db, claim_id: int, now: datetime) -> int:
    """The child says it is done. Returns the completion id."""
    with write(db):
        row = _unfinished(db, claim_id, now)
        on = date.fromisoformat(row["day"]) if row["day"] else now.date()
        return rules.tap(db, row["taker"], "claim_id", claim_id, on, row["points"], not row["requires_approval"], now)


def put_back(db, claim_id: int, now: datetime) -> None:
    with write(db):
        _unfinished(db, claim_id, now)
        db.execute("UPDATE quest_claims SET released_at = ? WHERE id = ?", (to_utc(now), claim_id))


def badge_counts(db, child_id: int) -> list[sqlite3.Row]:
    """Each badge with the child's finished quests. A badge no quest uses yet is left out."""
    return db.execute(
        """SELECT * FROM (SELECT b.*, (SELECT COUNT(*) FROM completions c JOIN quest_claims q ON q.id = c.claim_id
                    JOIN tasks t ON t.id = q.quest_id
                    WHERE c.child_id = ? AND c.status = 'approved' AND t.category = b.category) AS done FROM badges b) b
           WHERE done > 0 OR EXISTS (SELECT 1 FROM tasks t WHERE t.kind = 'quest' AND t.active = 1 AND t.category = b.category)
           ORDER BY id""", (child_id,)).fetchall()
