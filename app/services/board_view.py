"""Reads the database into what the board templates show. Changes nothing."""

from dataclasses import replace
from datetime import date, datetime, time, timedelta

from ..db import get_setting
from . import quests, rules

LINGER = timedelta(seconds=60)  # a finished or expired tile stays this long, then fades from the board
DAY_ICONS = {"school": "🎒", "daycare": "🐻", "home": "🏠"}


def clock(when) -> tuple[str, str]:
    """17:40 -> ('5:40', 'pm')"""
    return f"{when.hour % 12 or 12}:{when.minute:02d}", "am" if when.hour < 12 else "pm"


def label(when) -> str:
    return " ".join(clock(when))


def _local(text: str, now: datetime) -> datetime:
    """A stored timestamp as naive local time."""
    return rules.from_utc(text, now).replace(tzinfo=None)


def day_label(on: date) -> str:
    return f"{on:%A} · {on:%B} {on.day}"


def board(db, now: datetime) -> dict:
    """Everything the board needs."""
    hour, ampm = clock(now)
    return {
        "now": now, "family_name": get_setting(db, "family_name", "Our family"),
        "day_label": day_label(now.date()), "clock": hour, "clock_ampm": ampm,
        "on": now.date().isoformat(), "skip_day": rules.is_skip_day(db, now.date()),
        "goals": [_goal(db, g, now) for g in rules.running_goals(db, now)], "kids": kids(db, now),
        "quests": [dict(q, last=_until(q["until"], now)) for q in quests.on_board(db, now)],
    }


def celebrate(db, view: dict, seen: int | None, just: tuple | None) -> None:
    """Mark what moves this once, in what board() returned.

    seen: the last ledger line this screen has shown. Stars that came in since are news, on each screen for itself.
    A page that was just loaded has seen nothing and celebrates nothing.
    just: the tap this answers, as ("tap", completion id), or the quest a child took, as ("claim", claim id)."""
    news = rules.stars_since(db, seen) if seen is not None else []
    paid = {n["ref_id"] for n in news if n["ref_type"] == "completion"}
    for kid in view["kids"]:
        kid["got"] = sum(n["delta"] for n in news if n["child_id"] == kid["id"])
        for tile in kid["shown"]:
            if just and tile.get("tap" if just[0] == "tap" else "claim") == just[1]:
                tile["move"] = just[0]
                kid["hops"] = True
            elif tile.get("tap") in paid and tile["state"] == "done":
                tile["move"] = "paid"
    if not news:
        return
    for goal, row in zip(view["goals"], rules.running_goals(db, now=view["now"])):
        before = rules.goal_progress(db, row, seen)
        if goal["earned"] > before:
            percent = min(100, before * 100 // goal["target"])
            goal["from"] = round(100 - percent * 100 / goal["percent"]) if goal["percent"] else 0
            goal["won"] = any(before < t["target"] <= goal["earned"] for t in goal["tiers"])


def kids(db, now) -> list[dict]:
    tasks, later_tasks = _tasks_to_show(db, now)
    result, shelf = [], rewards(db)
    for child in children(db):
        mine = [tile for t in tasks if t["child_id"] == child["id"] and (tile := task_tile(db, t, now))]
        scheduled = rules.scheduled_routines(db, now.date(), child["id"])
        later_routines = [r for r in scheduled if not r["begun"] and rules.shows_later(r, now.date(), now)]
        routines = [routine_tile(db, r, child["id"], now) for r in scheduled if r not in later_routines]
        later = [r["from_time"] for r in later_routines] + [t["from_time"] for t in later_tasks if t["child_id"] == child["id"]]
        # In the order of the day: routines due by noon, then jobs, then the other routines.
        early = [r for r in routines if r["early"]]
        late = [r for r in routines if not r["early"]]
        tiles = early + mine + [quest_tile(q, now) for q in quests.claims(db, child["id"], now)] + late
        for tile in tiles:  # seconds left on the board; None while there is still something to do or to wait for
            tile["leaves"] = tile["ended"] and max(0, round((tile["ended"] + LINGER - now.replace(tzinfo=None)).total_seconds()))
        result.append({"id": child["id"], "name": child["name"], "color": child["color"], "avatar": child["avatar"],
                       "day": day_tag(db, child["id"], now.date()),
                       "balance": rules.balance(db, child["id"]), "week": rules.week_stars(db, child["id"], now),
                       # The word under the stars, which open the prizes. None without any rewards.
                       "prizes": shelf and ("asked" if any(child["id"] in r["asked_by"] for r in shelf) else "prizes"),
                       "tiles": tiles, "shown": [t for t in tiles if t["leaves"] != 0],
                       "more_at": label(time.fromisoformat(min(later))) if later else None,
                       "past": [t for t in tiles if t["leaves"] == 0]})
    return result


def day_tag(db, child_id, on) -> dict | None:
    """The kind of day, for a child who has more than one kind."""
    if not db.execute("SELECT 1 FROM child_week WHERE child_id = :c UNION ALL "
                      "SELECT 1 FROM day_changes WHERE child_id = :c", {"c": child_id}).fetchone():
        return None
    kind = rules.day_type(db, child_id, on)
    return {"icon": DAY_ICONS[kind], "label": f"{kind.capitalize()} day"}


def children(db) -> list:
    return db.execute("SELECT * FROM children WHERE active = 1 ORDER BY sort, id").fetchall()


def _tasks_to_show(db, now) -> tuple[list, list]:
    """Today's jobs, plus any already tapped or missed today that have since been rescheduled. Then the jobs that come later today."""
    on = now.date().isoformat()
    touched = db.execute(
        """SELECT * FROM tasks WHERE id IN
             (SELECT task_id FROM completions WHERE on_date = :on AND status <> 'rejected' AND task_id IS NOT NULL
              UNION SELECT task_id FROM misses WHERE on_date = :on)""", {"on": on}).fetchall()
    shown, later = {t["id"]: t for t in touched}, []
    for task in rules.scheduled_tasks(db, now.date()):
        if rules.opened_after_closing(db, task, now.date(), now):
            continue
        if rules.shows_later(task, now.date(), now) and task["id"] not in shown:
            later.append(task)
        else:
            shown[task["id"]] = task
    return sorted(shown.values(), key=lambda t: (t["sort"], t["id"])), later


def task_tile(db, row, now) -> dict | None:
    """None for something that did not happen today and can no longer be tapped."""
    on, today = now.date().isoformat(), now.date()
    when = now.replace(tzinfo=None)
    task = rules.task_rules(row)
    quick = task.is_quick(today, when)
    tile = {
        "id": row["id"], "title": row["title"], "icon": row["icon"] or "⭐", "routine": False,
        "state": "open", "quick": quick, "at": None, "note": None, "ended": None, "back": None,
        "value": task.value_at(today, when), "later_value": task.points,
        "quick_until": clock(task.quick_until)[0] if quick else None,
        "due": label(task.due) if task.due and not rules.is_skip_day(db, today) else None,
        "choice": None, "pick": False, "quick_bonus": task.quick_bonus,
        "choices": [dict(o, icon=o["icon"] or row["icon"] or "⭐", chosen=False,
                         value=replace(task, points=o["points"]).value_at(today, when))
                    for o in rules.task_options(db, row["id"])],
        "extras": [dict(e, icon=e["icon"] or "⭐", chosen=False) for e in rules.task_extras(db, row["id"])], "added": [],
    }
    tile["pick"] = bool(tile["choices"] or tile["extras"])
    if row["happens"] == "each":
        return _each_time(db, tile, task, now)
    if tile["choices"]:
        tile.update(value=max(c["value"] for c in tile["choices"]))
    tap = db.execute("SELECT c.*, o.title AS choice FROM completions c LEFT JOIN task_options o ON o.id = c.option_id "
                     "WHERE c.task_id = ? AND c.on_date = ? AND c.status <> 'rejected'", (row["id"], on)).fetchone()
    if tap:  # the value froze at the tap
        waiting = tap["status"] == "pending"
        still_open = waiting and when < rules.closes_at(db, task, today)
        if not waiting:
            tile["ended"] = _local(tap["decided_at"] or tap["created_at"], now)
        tile.update(state="pending" if waiting else "done", quick=False, value=tap["value"], choice=tap["choice"],
                    at=label(rules.from_utc(tap["created_at"], now)),
                    pick=waiting and bool(tile["extras"] or tile["choices"] and still_open),
                    back=tap["id"] if still_open else None)
        for choice in tile["choices"]:
            choice["chosen"] = choice["id"] == tap["option_id"]
        tile["tap"] = tap["id"]
        added = rules.tapped_extras(db, tap["id"])
        tile["added"] = [e["icon"] or "⭐" for e in added if e["granted"]]
        tile["base"] = tap["value"] - sum(e["worth"] for e in added if e["granted"])
        for extra in tile["extras"]:
            extra["chosen"] = extra["id"] in {e["id"] for e in added}
        return tile
    miss = db.execute(
        "SELECT m.*, (SELECT delta FROM ledger WHERE ref_type = 'miss' AND ref_id = m.id AND delta < 0) AS taken, "
        "EXISTS (SELECT 1 FROM completions c WHERE c.task_id = m.task_id AND c.on_date = m.on_date "
        "        AND c.status = 'rejected' AND c.decided_at = m.missed_at) AS sent_back "
        "FROM misses m WHERE task_id = ? AND on_date = ?", (row["id"], on)).fetchone()
    if row["happens"] and not miss and when >= rules.closes_at(db, task, today):
        return None
    if miss and miss["forgiven_at"]:
        tile.update(state="closed", quick=False, value=None, note="Closed. No stars lost")
    elif not miss and when >= rules.closes_at(db, task, today) + rules.GRACE:
        # The sweep has passed it by: the job came onto today's board after its time, with another kind of day.
        tile.update(state="closed", quick=False, value=None, note="Closed. No stars lost")
    elif miss or when >= rules.closes_at(db, task, today):
        tile.update(state="missed", quick=False, value=miss["taken"] if miss else None,
                    at=label(task.due) if task.due else "midnight")
    if tile["state"] != "open":  # a miss is written down one GRACE after the deadline, or when a parent sends a late tap back
        tile["ended"] = (_local(miss["missed_at"], now) - (timedelta(0) if miss["sent_back"] else rules.GRACE)
                         if miss else rules.closes_at(db, task, today))
    tile["pick"] = tile["pick"] and tile["state"] == "open"
    return tile


def _each_time(db, tile, task, now) -> dict | None:
    """The tile of a job that is tapped each time it happens. It rests after a tap, then it is there again."""
    today, when = now.date(), now.replace(tzinfo=None)
    taps = rules.day_taps(db, tile["id"], today)
    closed = when >= rules.closes_at(db, task, today)
    waiting = [t for t in taps if t["status"] == "pending"]
    tile["again"] = not closed
    if taps and (closed or rules.resting(taps[-1], now)):
        last = (waiting or taps)[-1] if closed else taps[-1]
        pending = last["status"] == "pending"
        tile.update(state="pending" if pending else "done", quick=False, value=last["value"], tap=last["id"],
                    at=label(rules.from_utc(last["created_at"], now)), back=last["id"] if pending and not closed else None,
                    ended=rules.closes_at(db, task, today) if closed and not pending else None)
    elif closed:
        return None
    elif taps:
        tile["note"] = f"{len(taps)} today" + (f" · {len(waiting)} waiting for a grown-up" if waiting else "")
    else:
        tile["note"] = "each time"
    return tile


def _last_day(until: datetime, now) -> str:
    left = (until.date() - now.date()).days - 1
    return "today" if left <= 0 else "tomorrow" if left == 1 else f"{until - timedelta(days=1):%A}" if left < 7 else (
        f"{until - timedelta(days=1):%B} {(until - timedelta(days=1)).day}")


def _until(ends: datetime | None, now) -> str | None:
    """A time today, or the last day."""
    return ends and (label(ends) if ends.time() != time.min else _last_day(ends, now))


def quest_tile(row, now) -> dict:
    """A quest the child has taken. Its id is that of the claim."""
    done = row["status"] == "approved"
    ends = rules.quest_end(row, now)
    until = _until(ends, now)
    return {"id": row["claim_id"], "claim": row["claim_id"], "tap": row["tap_id"], "title": row["title"], "icon": row["icon"] or "⭐", "routine": False, "quest": True,
            "state": "done" if done else "pending" if row["status"] else "open", "quick": False, "choice": None, "pick": False,
            "value": row["points"] if row["value"] is None else row["value"], "due": None,
            "note": None if row["status"] else f"quest · until {until}" if until else "quest",
            "at": label(rules.from_utc(row["tapped_at"], now)) if row["status"] else None,
            "back": row["tap_id"] if row["status"] == "pending" and (
                not ends or ends > (now - rules.GRACE).replace(tzinfo=None)) else None,
            "ended": _local(row["decided_at"], now) if done else None}


def routine_tile(db, row, child_id, now) -> dict:
    on, today = now.date().isoformat(), now.date()
    when = now.replace(tzinfo=None)
    routine = rules.routine_rules(row)
    steps = [dict(s, icon=s["icon"] or "⭐", done=s["tapped_at"] is not None) for s in db.execute(
        """SELECT s.*, c.created_at AS tapped_at FROM routine_steps s
           LEFT JOIN completions c ON c.step_id = s.id AND c.child_id = ? AND c.on_date = ? AND c.status <> 'rejected'
           WHERE s.routine_id = ? AND s.active = 1 ORDER BY s.sort, s.id""", (child_id, on, row["id"]))]
    bonus_won = db.execute(
        "SELECT 1 FROM ledger WHERE ref_type = 'routine' AND ref_id = ? AND child_id = ? AND on_date = ?",
        (row["id"], child_id, on)).fetchone() is not None
    finished = bool(steps) and all(s["done"] for s in steps)
    last_tap = _local(max(s["tapped_at"] for s in steps), now) if finished else None
    closed = not finished and when >= rules.closes_at(db, routine, today)
    quick = not finished and not closed and routine.is_quick(today, when)
    counted = [s for s in steps if s["done"] or not closed]
    ends = routine.quick_until or routine.due
    return {
        "id": row["id"], "title": row["title"], "icon": row["icon"] or "⭐", "routine": True,
        "steps": steps, "done_count": sum(s["done"] for s in steps),
        "state": "done" if finished else "closed" if closed else "open",
        "at": label(last_tap) if finished else None,
        "ended": last_tap or (rules.closes_at(db, routine, today) if closed else None),
        "quick": quick, "bonus_won": bonus_won, "quick_bonus": routine.quick_bonus,
        "quick_until": label(routine.quick_until) if routine.quick_until else None,
        "value": sum(s["points"] for s in counted) + (routine.quick_bonus if bonus_won or quick else 0),
        "early": ends is not None and ends.hour < 12,
    }


def _goal(db, goal, now) -> dict:
    earned, tiers = rules.goal_progress(db, goal), rules.goal_tiers(goal)
    top = tiers[-1]["target"]
    tiers = [dict(t, icon=t["icon"] or "⭐", reached=earned >= t["target"], to_go=t["target"] - earned,
                  mark=t["target"] * 100 // top) for t in tiers]
    ends = date.fromisoformat(goal["ends_on"])
    left = (ends - now.date()).days
    return {"id": goal["id"], "title": goal["title"], "icon": goal["icon"] or "⭐", "tiers": tiers, "earned": earned, "target": top,
            "period": "this week" if goal["repeats_weekly"] else
                      f"{left} days" if left > 1 else "1 day left" if left else "last day",
            "ends": f"{ends:%A} night" if left < 7 else f"{ends:%B} {ends.day}",
            "percent": min(100, earned * 100 // top),
            "next": next((t for t in tiers if not t["reached"]), None)}  # None: all of it is reached


def goal_jar(db, goal_id, now) -> dict | None:
    """A running goal, with what each child put in. The children stay in their usual order, whoever has more."""
    row = next((g for g in rules.running_goals(db, now) if g["id"] == goal_id), None)
    if not row:
        return None
    goal, shares = _goal(db, row, now), rules.goal_shares(db, row)
    givers = [dict(c, gave=max(0, shares.get(c["id"], 0))) for c in db.execute("SELECT * FROM children ORDER BY sort, id")
              if c["active"] or shares.get(c["id"], 0) > 0]  # the stars of a child who left the board still count
    given = sum(c["gave"] for c in givers)
    for child in givers:
        child["height"] = round(child["gave"] * goal["percent"] / given, 2) if given else 0
    # Missed jobs can cost a child more than they brought. The others' stars then add up to more than the goal has.
    return dict(goal, givers=givers, lost=given - goal["earned"])


def rewards(db) -> list[dict]:
    """What the stars can get, each with the ids of the children who asked for it."""
    asked = db.execute("SELECT reward_id, child_id FROM redemptions WHERE status = 'pending'").fetchall()
    return [dict(r, icon=r["icon"] or "🎁", asked_by={a["child_id"] for a in asked if a["reward_id"] == r["id"]})
            for r in db.execute("SELECT * FROM rewards WHERE active = 1 ORDER BY sort, id")]
