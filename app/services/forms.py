"""Reads, checks and saves the job and routine forms."""

from datetime import date, datetime, time, timedelta

from ..db import write
from .rules import DAY_TYPES, from_utc, to_utc
from .scoring import Routine, Task

MAX_STARS = 1000
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
SPARE_ROWS = 4  # empty rows after the steps of a routine or the choices of a job


def day_names(days: str | None) -> str:
    chosen = sorted(int(d) for d in (days or "").split(",") if d)
    if len(chosen) == 7:
        return "every day"
    return {(0, 1, 2, 3, 4): "weekdays", (5, 6): "weekends"}.get(
        tuple(chosen), ", ".join(DAYS[d] for d in chosen) or "no days")


def schedule_names(days: str | None, day_types: str | None) -> str:
    if not day_types:
        return day_names(days)
    kinds = " and ".join(f"{kind} days" for kind in day_types.split(","))
    return kinds if day_names(days) == "every day" else f"{day_names(days)} · only {kinds}"


class Form:
    """values holds what the page shows; errors holds what is wrong with it."""

    def __init__(self, values: dict):
        self.values = values
        self.errors: list[str] = []

    # Readers. Each notes an error and returns a harmless value when the input is wrong.

    def text(self, data, name, label, limit) -> str:
        value = data.get(name, "").strip()[:limit]
        if not value:
            self.errors.append(f"{label} is empty.")
        return value

    def stars(self, text, label) -> int:
        text = (text or "").strip() or "0"
        if text.isascii() and text.isdigit() and int(text) <= MAX_STARS:
            return int(text)
        self.errors.append(f"{label} must be a whole number from 0 to {MAX_STARS}.")
        return 0

    def clock(self, data, name) -> str | None:
        text = data.get(name, "").strip()
        if not text:
            return None
        try:
            return time.fromisoformat(text).strftime("%H:%M")
        except ValueError:
            self.errors.append("Write times like 18:00.")
            return None

    def numbers(self, data, name, label) -> list[int]:
        chosen = sorted({int(v) for v in data.getlist(name) if v.isascii() and v.isdigit()})
        if not chosen:
            self.errors.append(f"Choose {label}.")
        return chosen

    def days(self, data) -> list[int]:
        return [d for d in self.numbers(data, "days", "at least one day") if d <= 6]

    def day_types(self, data) -> str | None:
        """None when all or none are chosen: every kind of day."""
        chosen = [kind for kind in DAY_TYPES if kind in data.getlist("day_types")]
        return ",".join(chosen) if 0 < len(chosen) < len(DAY_TYPES) else None

    def rows(self, data, prefix, label) -> list[dict]:
        """The steps of a routine or the choices of a job, in the order given. An emptied name removes the row."""
        rows = []
        for order, row_id, title, icon, points in zip(
                *(data.getlist(f"{prefix}_{column}") for column in ("order", "id", "title", "icon", "points"))):
            if title.strip():
                rows.append({"order": int(order) if order.isascii() and order.isdigit() else 99,
                             "id": int(row_id) if row_id.isascii() and row_id.isdigit() else "",
                             "title": title.strip()[:60], "icon": icon.strip()[:16], "points": self.stars(points, label)})
        return sorted(rows, key=lambda r: r["order"])

    @staticmethod
    def load_rows(db, table, owner, owner_id) -> list[dict]:
        return [dict(r, icon=r["icon"] or "") for r in db.execute(
            f"SELECT id, title, icon, points FROM {table} WHERE {owner} = ? AND active = 1 ORDER BY sort, id", (owner_id,))]

    @staticmethod
    def padded(rows: list[dict]) -> list[dict]:
        return rows + [{"id": "", "title": "", "icon": "", "points": 1}] * SPARE_ROWS

    @staticmethod
    def save_rows(db, table, owner, owner_id, rows) -> None:
        """Removed rows are switched off, because past taps still point at them."""
        db.execute(f"UPDATE {table} SET active = 0 WHERE {owner} = ?", (owner_id,))
        for sort, r in enumerate(r for r in rows if r["title"]):
            row = (r["title"], r["icon"] or None, r["points"], sort)
            cursor = db.execute(f"UPDATE {table} SET title = ?, icon = ?, points = ?, sort = ?, active = 1 "
                                f"WHERE id = ? AND {owner} = ?", (*row, r["id"] or None, owner_id))
            if not cursor.rowcount:
                db.execute(f"INSERT INTO {table} (title, icon, points, sort, {owner}) VALUES (?, ?, ?, ?, ?)",
                           (*row, owner_id))

    def check_times(self, rules, **extra) -> None:
        """Let the scoring rules judge the combination of times and stars."""
        if self.errors:
            return
        v = self.values
        try:
            rules(quick_bonus=v["quick_bonus"], quick_until=v["quick_until"] and time.fromisoformat(v["quick_until"]),
                  due=v["due_time"] and time.fromisoformat(v["due_time"]), **extra)
        except ValueError as error:
            self.errors.append(str(error))


class TaskForm(Form):
    COLUMNS = ("title", "icon", "points", "quick_bonus", "quick_until", "due_time", "due_date", "miss_penalty",
               "requires_approval", "active", "day_types")

    @classmethod
    def blank(cls, today: date):
        return cls({"kind": "chore", "title": "", "icon": "", "points": 5, "quick_bonus": 0, "quick_until": None,
                    "due_time": None, "due_date": today.isoformat(), "miss_penalty": 0, "requires_approval": 1,
                    "active": 1, "days": list(range(7)), "day_types": None, "children": [], "options": cls.padded([])})

    @classmethod
    def load(cls, db, task):
        days = [r["weekday"] for r in db.execute("SELECT weekday FROM task_days WHERE task_id = ?", (task["id"],))]
        return cls({**dict(task), "icon": task["icon"] or "", "days": sorted(days), "children": [task["child_id"]],
                    "options": cls.padded(cls.load_rows(db, "task_options", "task_id", task["id"]))})

    @classmethod
    def read(cls, data, task=None):
        """An existing job keeps its kind and child, so its history stays true."""
        form = cls({})
        options = form.rows(data, "option", "Stars for a choice")
        kind = task["kind"] if task else "oneoff" if data.get("kind") == "oneoff" else "chore"
        form.values = {
            "kind": kind, "title": form.text(data, "title", "The name", 60), "icon": data.get("icon", "").strip()[:16],
            "points": form.stars(data.get("points"), "Stars"),
            "quick_bonus": form.stars(data.get("quick_bonus"), "The quick bonus"),
            "quick_until": form.clock(data, "quick_until"), "due_time": form.clock(data, "due_time"),
            "due_date": None, "miss_penalty": form.stars(data.get("miss_penalty"), "Stars lost"),
            "requires_approval": int("requires_approval" in data), "active": int("active" in data or task is None),
            "days": form.days(data) if kind == "chore" else [],
            "day_types": form.day_types(data) if kind == "chore" else None,
            "children": [] if task else form.numbers(data, "children", "at least one child"),
            "options": cls.padded(options),
        }
        if len(options) == 1:
            form.errors.append("Give at least two choices, or none.")
        elif options:
            form.values["points"] = max(o["points"] for o in options)
        if kind == "oneoff":
            try:
                form.values["due_date"] = date.fromisoformat(data.get("due_date", "")).isoformat()
            except ValueError:
                form.errors.append("Choose a date.")
        form.check_times(Task, points=form.values["points"], miss_penalty=form.values["miss_penalty"])
        return form

    def _row(self) -> dict:
        return {c: self.values[c] for c in self.COLUMNS} | {"icon": self.values["icon"] or None}

    def create(self, db, now) -> None:
        """One job for each chosen child."""
        row = self._row() | {"kind": self.values["kind"], "active_from": to_utc(now)}
        with write(db):
            known = [r["id"] for r in db.execute("SELECT id FROM children WHERE active = 1 ORDER BY sort")]
            for child_id in (c for c in known if c in self.values["children"]):
                values = row | {"child_id": child_id}
                cursor = db.execute(f"INSERT INTO tasks ({', '.join(values)}) "
                                    f"VALUES ({', '.join(':' + c for c in values)})", values)
                self._save_parts(db, cursor.lastrowid)

    def update(self, db, task, now) -> None:
        with write(db):
            row = self._row()
            old_days = [r["weekday"] for r in db.execute(
                "SELECT weekday FROM task_days WHERE task_id = ? ORDER BY weekday", (task["id"],))]
            rescheduled = (row["due_time"] != task["due_time"] or row["due_date"] != task["due_date"]
                           or old_days != self.values["days"] or row["day_types"] != task["day_types"]
                           or (row["active"] and not task["active"]))
            # Deadlines before the change are never held against the new schedule.
            row["active_from"] = to_utc(now) if rescheduled else task["active_from"]
            db.execute(f"UPDATE tasks SET {', '.join(f'{c} = :{c}' for c in row)} WHERE id = :id",
                       row | {"id": task["id"]})
            self._save_parts(db, task["id"])

    def _save_parts(self, db, task_id) -> None:
        self.save_rows(db, "task_options", "task_id", task_id, self.values["options"])
        db.execute("DELETE FROM task_days WHERE task_id = ?", (task_id,))
        db.executemany("INSERT INTO task_days (task_id, weekday) VALUES (?, ?)",
                       [(task_id, d) for d in self.values["days"]])


class RoutineForm(Form):
    @classmethod
    def blank(cls):
        return cls({"title": "", "icon": "", "quick_until": None, "due_time": None, "quick_bonus": 0, "active": 1,
                    "days": list(range(7)), "day_types": None, "children": [], "steps": cls.padded([])})

    @classmethod
    def load(cls, db, routine):
        def column(sql):
            return [r[0] for r in db.execute(sql, (routine["id"],))]
        return cls({**dict(routine), "icon": routine["icon"] or "", "steps": cls.padded(cls.load_rows(db, "routine_steps", "routine_id", routine["id"])),
                    "days": column("SELECT weekday FROM routine_days WHERE routine_id = ?"),
                    "children": column("SELECT child_id FROM routine_children WHERE routine_id = ?")})

    @classmethod
    def read(cls, data):
        form = cls({})
        steps = form.rows(data, "step", "Stars for a step")
        form.values = {
            "title": form.text(data, "title", "The name", 60), "icon": data.get("icon", "").strip()[:16],
            "quick_bonus": form.stars(data.get("quick_bonus"), "The bonus"),
            "quick_until": form.clock(data, "quick_until"), "due_time": form.clock(data, "due_time"),
            "active": int("active" in data), "days": form.days(data),
            "day_types": form.day_types(data),
            "children": form.numbers(data, "children", "at least one child"), "steps": cls.padded(steps),
        }
        if not steps:
            form.errors.append("Add at least one step.")
        form.check_times(Routine)
        return form

    def save(self, db, routine_id: int | None) -> None:
        v = self.values
        row = {c: v[c] for c in ("title", "quick_until", "due_time", "quick_bonus", "active", "day_types")} | {"icon": v["icon"] or None}
        with write(db):
            if routine_id is None:
                routine_id = db.execute(f"INSERT INTO routines ({', '.join(row)}) "
                                        f"VALUES ({', '.join(':' + c for c in row)})", row).lastrowid
            else:
                db.execute(f"UPDATE routines SET {', '.join(f'{c} = :{c}' for c in row)} WHERE id = :id",
                           row | {"id": routine_id})
            db.execute("DELETE FROM routine_days WHERE routine_id = ?", (routine_id,))
            db.executemany("INSERT INTO routine_days (routine_id, weekday) VALUES (?, ?)",
                           [(routine_id, d) for d in v["days"]])
            db.execute("DELETE FROM routine_children WHERE routine_id = ?", (routine_id,))
            db.executemany("INSERT INTO routine_children (routine_id, child_id) "
                           "SELECT ?, id FROM children WHERE id = ?", [(routine_id, c) for c in v["children"]])
            self.save_rows(db, "routine_steps", "routine_id", routine_id, v["steps"])


def last_day(expires_at: str, now) -> date:
    """A quest expires at the midnight after its last day."""
    return (from_utc(expires_at, now) - timedelta(seconds=1)).date()


class QuestForm(Form):
    EVERY_CHILD = 1000  # max_takers when each child can do it once

    @classmethod
    def blank(cls):
        return cls({"title": "", "icon": "", "points": 10, "category": None, "max_takers": 1, "last_day": None,
                    "requires_approval": 1, "active": 1})

    @classmethod
    def load(cls, quest, now):
        return cls({**dict(quest), "icon": quest["icon"] or "",
                    "last_day": quest["expires_at"] and last_day(quest["expires_at"], now).isoformat()})

    @classmethod
    def read(cls, data, now, new):
        form = cls({})
        form.values = {
            "title": form.text(data, "title", "The name", 60), "icon": data.get("icon", "").strip()[:16],
            "points": form.stars(data.get("points"), "Stars"), "category": data.get("category", "")[:40] or None,
            "max_takers": cls.EVERY_CHILD if data.get("takers") == "every" else 1, "last_day": None,
            "requires_approval": int("requires_approval" in data), "active": int("active" in data or new),
        }
        if data.get("last_day"):
            try:
                form.values["last_day"] = date.fromisoformat(data["last_day"]).isoformat()
            except ValueError:
                form.errors.append("Choose a date.")
        return form

    def save(self, db, quest_id: int | None, now) -> None:
        row = {c: self.values[c] for c in ("title", "points", "category", "max_takers", "requires_approval", "active")}
        row["icon"] = self.values["icon"] or None
        last = self.values["last_day"]
        row["expires_at"] = last and to_utc(datetime.combine(date.fromisoformat(last) + timedelta(days=1), time(), now.tzinfo))
        with write(db):
            if quest_id is None:
                row |= {"kind": "quest", "active_from": to_utc(now)}
                db.execute(f"INSERT INTO tasks ({', '.join(row)}) VALUES ({', '.join(':' + c for c in row)})", row)
            else:
                db.execute(f"UPDATE tasks SET {', '.join(f'{c} = :{c}' for c in row)} WHERE id = :id", row | {"id": quest_id})


class PerkForm(Form):
    """What the parents give for a level. The number of a row is the level."""

    @classmethod
    def load(cls, db):
        rows = db.execute("SELECT id, title, icon, level AS points FROM perks WHERE active = 1 ORDER BY level, id")
        return cls({"perks": cls.padded([dict(r, icon=r["icon"] or "") for r in rows])})

    @classmethod
    def read(cls, data):
        form = cls({})
        rows = form.rows(data, "perk", "The level")
        form.values = {"perks": cls.padded(rows)}
        if any(r["points"] < 2 for r in rows) and not form.errors:
            form.errors.append("Choose level 2 or higher. Everyone starts at level 1.")
        return form

    def save(self, db) -> None:
        """A removed perk is switched off, so the children it was given to still see it."""
        with write(db):
            db.execute("UPDATE perks SET active = 0")
            for r in (r for r in self.values["perks"] if r["title"]):
                values = (r["title"], r["icon"] or None, r["points"])
                if not r["id"] or not db.execute("UPDATE perks SET title = ?, icon = ?, level = ?, active = 1 WHERE id = ?",
                                                 (*values, r["id"])).rowcount:
                    db.execute("INSERT INTO perks (title, icon, level) VALUES (?, ?, ?)", values)


class BadgeForm(Form):
    """All badges for quests at once. The number of a row is how many quests win the badge."""

    @classmethod
    def load(cls, db):
        rows = db.execute("SELECT id, name AS title, icon, threshold AS points FROM badges ORDER BY id")
        return cls({"badges": cls.padded([dict(r, icon=r["icon"] or "") for r in rows])})

    @classmethod
    def read(cls, data):
        form = cls({})
        rows = form.rows(data, "badge", "The number of quests")
        form.values = {"badges": cls.padded(rows)}
        if any(not r["points"] for r in rows) and not form.errors:
            form.errors.append("A badge needs at least 1 quest.")
        return form

    def save(self, db) -> None:
        """A removed badge is deleted: what a child has done is counted from the quests themselves."""
        rows = [r for r in self.values["badges"] if r["title"]]
        with write(db):
            kept = [r["id"] for r in rows if r["id"]]
            db.execute(f"DELETE FROM badges WHERE id NOT IN ({', '.join('?' * len(kept))})", kept)
            for r in rows:
                values = (r["title"], r["icon"] or None, r["points"])
                if not r["id"] or not db.execute("UPDATE badges SET name = ?, icon = ?, threshold = ? WHERE id = ?",
                                                 (*values, r["id"])).rowcount:
                    db.execute("INSERT INTO badges (name, icon, threshold, category) "
                               "VALUES (?, ?, ?, 'badge-' || lower(hex(randomblob(4))))", values)
