"""Fill an empty data folder with an invented family and a week of history.

    python -m scripts.seed_demo demo-data
    CHORE_DATA=demo-data gunicorn --bind 127.0.0.1:8787 --threads 4 "app:create_app()"
"""

import json
import sys
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

from werkzeug.datastructures import MultiDict

from app import create_app
from app.db import get_db
from app.services import avatar, forms, hero, quests, rules

ROOT = Path(__file__).resolve().parent.parent
HISTORY_DAYS = 6
EVERY_DAY = [str(d) for d in range(7)]

ROUTINES = [
    dict(title="Out-the-door morning", icon="🎒", quick_until="07:45", day_types=["school", "daycare"], steps=[
        ("👕", "Put on clothes"), ("🍳", "Eat breakfast"), ("toothbrush", "Brush your teeth"),
        ("🎒", "Bag by the door")]),
    dict(title="Slow morning", icon="🌞", quick_until="09:30", day_types=["home"], steps=[
        ("🍳", "Eat breakfast"), ("👕", "Put on clothes"), ("toothbrush", "Brush your teeth"),
        ("🛏️", "Make your bed")]),
    dict(title="Bedtime routine", icon="🌙", quick_until="20:30", from_time="18:30", steps=[
        ("toothbrush", "Brush your teeth"), ("basket", "Dirty clothes in the laundry"),
        ("👕", "Pajamas on"), ("📖", "Story in bed")]),
]
JOBS = [  # child, then the form's fields
    (1, dict(title="Clean your room", icon="broom", points=10, quick_bonus=5, quick_until="18:00", due_time="20:00")),
    (1, dict(title="Read 15 minutes", icon="📖", points=5, due_time="20:00", day_types=["home"])),
    (2, dict(title="Set the table", icon="🍽️", points=10, quick_bonus=3, quick_until="17:45", due_time="18:30")),
    (2, dict(title="Tidy the art table", icon="🎨", points=5, due_time="16:00", miss_penalty=3)),
    (3, dict(title="Toys in the bin", icon="🐻", points=5, quick_bonus=3, quick_until="18:00", due_time="20:00")),
    (3, dict(title="Socks in the basket", icon="sock", points=3, due_time="20:00")),
    (1, dict(title="Homework", icon="✏️", points=5, due_time="20:00", day_types=["school"])),
    *((child, dict(title="Dinner", icon="🍝", from_time="17:00", due_time="19:30")) for child in (1, 2, 3)),
]
DINNER = [("😋", "Ate all", "5"), ("🥄", "Ate some", "2")]  # a job with choices
EXTRAS = [("🍽️", "Put my dishes away", "2"), ("😊", "Ate without complaining", "1")]  # on top of dinner
QUESTS = [  # the last number is the child who did it during the week
    (dict(title="Read aloud to Finn", icon="📖", points=8, category="reader"), 1),
    (dict(title="Carry in the shopping", icon="🛒", points=6, category="helper"), 1),
    (dict(title="Help fold the laundry", icon="basket", points=6, category="helper"), 2),
    (dict(title="Draw a card for Grandma", icon="💌", points=8, category="artist"), 2),
    (dict(title="Feed the birds", icon="🐦", points=5, category="animals"), 3),
    (dict(title="Water the plants", icon="🌱", points=6, category="nature"), None),
    (dict(title="Sort the socks", icon="sock", points=8, category="helper"), None),
    (dict(title="Read a story aloud", icon="📚", points=10, category="reader", takers="every"), None),
]
SAVED = [("🍽️", "Clear the table", 5, 60, "helper"), ("🐻", "Clean up the toys", 5, 30, None), ("broom", "Tidy your room", 8, None, None)]
DAILY = [  # offered every day; who took it on the days before, and today if its time has passed
    (dict(title="The dogs' breakfast", icon="🐶", points=4, category="animals", from_time="06:00", due_time="10:00"), "07:30", (2, 3, 1, 3, 2, 3, 1)),
    (dict(title="The dogs' dinner", icon="🦴", points=4, category="animals", from_time="16:00", due_time="19:30"), "17:00", (None, 1, 3, 2, 3, 1, 3)),
]
PERKS = [("🍝", "Pick what we have for dinner", 3, None), ("🌙", "Stay up 15 minutes later", 6, None), ("🚲", "An outing with one parent", 10, 60),
         ("🏕️", "Sleep in the living room tent", 15, 90), ("🎂", "Bake any cake together", 20, 180)]
WEEK = {1: dict.fromkeys(range(5), "school"), 2: dict.fromkeys(range(5), "school"), 3: dict.fromkeys((0, 2, 4), "daycare")}
FIGURES = {
    1: dict(skin="tan", hair="spiky", haircolor="black", mouth="grin", clothes="hoodie", glasses="round", size="tall"),
    2: dict(skin="peach", hair="pigtails", haircolor="ginger", freckles="yes", clothes="dungarees", extra="bow"),
    3: dict(skin="light", hair="curls", haircolor="blond", mouth="cheeky", clothes="stripes", size="small"),
}


def seed(data_dir: Path, utcnow=lambda: datetime.now(UTC)) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    if any(data_dir.iterdir()):
        sys.exit(f"{data_dir} is not empty. Give a new folder, so nothing is overwritten.")
    today = utcnow().date()
    (data_dir / "setup.toml").write_text((ROOT / "setup.example.toml").read_text(encoding="utf-8") + f"""
[[goals]]
title = "Camping trip"
icon = "tent"
target = 1500
starts = {today - timedelta(days=HISTORY_DAYS)}
ends = {today + timedelta(days=24)}
""", encoding="utf-8")
    # Start the clock a week back, then live through the week.
    app = create_app({"DATA_DIR": data_dir, "UTCNOW": lambda: utcnow() - timedelta(days=HISTORY_DAYS + 1)})
    with app.app_context():
        db = get_db()
        now = utcnow().astimezone(app.config["ZONE"])
        start = now - timedelta(days=HISTORY_DAYS + 1)
        for child, parts in FIGURES.items():
            db.execute("UPDATE children SET avatar = ? WHERE id = ?", (json.dumps(avatar.clean(parts)), child))
        rules.save_week(db, WEEK, start)
        for r in ROUTINES:
            fields = MultiDict(dict(title=r["title"], icon=r["icon"], quick_until=r["quick_until"], quick_bonus="5", active="1", from_time=r.get("from_time", "")))
            fields.setlist("days", EVERY_DAY)
            fields.setlist("children", ["1", "2", "3"])
            fields.setlist("day_types", r.get("day_types", []))
            fields.setlist("step_order", [str(i) for i in range(len(r["steps"]))])
            fields.setlist("step_id", [""] * len(r["steps"]))
            fields.setlist("step_icon", [icon for icon, _ in r["steps"]])
            fields.setlist("step_title", [title for _, title in r["steps"]])
            fields.setlist("step_points", ["1"] * len(r["steps"]))
            forms.RoutineForm.read(fields).save(db, None)
        for child, job in JOBS:
            fields = MultiDict({k: str(v) for k, v in job.items() if k != "day_types"} | {"requires_approval": "1", "children": str(child)})
            fields.setlist("days", EVERY_DAY)
            fields.setlist("day_types", job.get("day_types", []))
            for prefix, rows in (("option", DINNER), ("extra", EXTRAS)) if job["title"] == "Dinner" else ():
                for number, row in enumerate(rows):
                    for column, value in zip(("order", "id", "icon", "title", "points"), (str(number), "", *row)):
                        fields.add(f"{prefix}_{column}", value)
            forms.TaskForm.read(fields).create(db, start)
        db.executemany("INSERT INTO saved_jobs (icon, title, points, minutes, category) VALUES (?, ?, ?, ?, ?)", SAVED)
        db.executemany("INSERT INTO perks (icon, title, level, refill) VALUES (?, ?, ?, ?)", PERKS)
        for number, (quest, child) in enumerate(QUESTS):
            when = start + timedelta(days=number % HISTORY_DAYS + 1)
            forms.QuestForm.read(MultiDict({k: str(v) for k, v in quest.items()} | {"requires_approval": "1"}), start, True).save(db, None, start)
            if child:
                quests.take(db, db.execute("SELECT MAX(id) FROM tasks").fetchone()[0], child, when)
                rules.approve(db, quests.finish(db, db.execute("SELECT MAX(id) FROM quest_claims").fetchone()[0], when), when)
        for quest, clock, takers in DAILY:
            fields = MultiDict({k: str(v) for k, v in quest.items()} | {"repeats": "days", "requires_approval": "1"})
            fields.setlist("days", EVERY_DAY)
            forms.QuestForm.read(fields, start, True).save(db, None, start)
            daily = db.execute("SELECT MAX(id) FROM tasks").fetchone()[0]
            for ago, child in enumerate(takers):
                when = datetime.combine(now.date() - timedelta(days=ago), time.fromisoformat(clock), now.tzinfo)
                if child and when < now:
                    quests.take(db, daily, child, when)
                    rules.approve(db, quests.finish(db, db.execute("SELECT MAX(id) FROM quest_claims").fetchone()[0], when), when)
        for ago in range(HISTORY_DAYS, -1, -1):
            live_through(db, now - timedelta(days=ago), now)
        for child in FIGURES:
            hero.give_perk(db, 1, child, now - timedelta(days=4))
        hero.pick_theme(db, 1, "neon")
        hero.pick_theme(db, 2, "forest")


def live_through(db, day, now) -> None:
    """One ordinary day, up to the present moment. Today, the evening jobs are left to try."""
    on, today = day.date(), day.date() == now.date()

    def at(clock):
        return datetime.combine(on, time.fromisoformat(clock), now.tzinfo)

    jobs = {t["id"] for t in rules.scheduled_tasks(db, on)}
    steps = db.execute("SELECT s.id, r.title, r.id AS routine_id FROM routine_steps s JOIN routines r ON r.id = s.routine_id "
                       "ORDER BY r.id, s.sort").fetchall()
    events = []
    for child, minutes in ((1, 10), (2, 15), (3, 20)):  # the third child is often too late for the bonus
        routines = {r["id"] for r in rules.scheduled_routines(db, on, child)}
        for number, step in enumerate(steps):
            if step["routine_id"] not in routines:
                continue
            hour = 20 if step["title"].startswith("Bedtime") else 7
            events.append((at(f"{hour:02d}:{(number % 4) * 7 + minutes:02d}"), rules.tap_step, step["id"], child))
    for task_id, clock in ((1, "17:30"), (2, "19:00"), (3, "17:40"), (4, "15:30"), (5, "18:20"), (6, "18:30"), (7, "16:30")):
        if task_id in jobs and not (task_id == 4 and on.toordinal() % 3 == 0):
            events.append((at(clock), rules.tap_task, task_id))
    for task_id in {8, 9, 10} & jobs:
        choices = rules.task_options(db, task_id)
        events.append((at("18:10"), rules.tap_task, task_id, choices[(on.toordinal() + task_id) % 3 == 0]["id"]))
    for when, action, *args in sorted(events, key=lambda e: e[0]):
        if today and (when > now or action is rules.tap_task and args != [3]):
            continue
        rules.sweep(db, when)
        tapped = action(db, args[0], *((args[1],) if action is rules.tap_step else ()), on, when,
                        *(args[1:] if action is rules.tap_task else ()))
        if action is rules.tap_task and not today:
            rules.approve(db, tapped, when + timedelta(minutes=30))
    if not today:
        rules.sweep(db, at("23:59"))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    seed(Path(sys.argv[1]))
    print(f"Ready. Start the app with CHORE_DATA={sys.argv[1]}")
