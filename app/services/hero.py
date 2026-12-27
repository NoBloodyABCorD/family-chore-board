"""A child's hero page: a level from every star ever earned, the gear that comes with it, and badges.

Nothing here is stored. It all follows from the ledger and the approved taps, so whatever is undone there
no longer counts here. Spending, misses and stars a parent takes away never lower a level.
"""

from datetime import timedelta

from flask import current_app, url_for

from ..db import get_setting
from . import avatar, quests, rules

EARNED = f"(l.kind IN ('earn','bonus','quest') AND {rules.NOT_UNDONE})"
AWARDED = f"(l.kind = 'adjustment' AND l.delta > 0 AND l.ref_type IS NULL AND {rules.NOT_UNDONE})"

# What a hero gets, and at which level. The pictures are in templates/_gear.html.
GEAR = ((2, "cape", "Cape"), (3, "boots", "Boots"), (5, "shield", "Shield"), (7, "wand", "Star wand"),
        (10, "owl", "Owl friend"), (13, "helmet", "Helmet"), (16, "tower", "Tower"), (20, "castle", "Castle"),
        (25, "wings", "Wings"), (30, "dragon", "Dragon friend"))
RANKS = ((30, "Star Legend"), (20, "Star Hero"), (10, "Star Knight"), (5, "Star Ranger"), (1, "Star Scout"))
METALS = ("bronze", "silver", "gold", "rainbow")
# icon, name, what is counted, and the count for each metal
BADGES = {
    "steps": ("toothbrush", "Routines", "steps", (25, 100, 400, 1000)),
    "on_time": ("⚡", "On time", "routines", (5, 25, 100, 300)),
    "jobs": ("broom", "Jobs", "jobs", (10, 50, 200, 500)),
    "cheers": ("💛", "Well done", "extra stars", (5, 20, 50, 150)),
    "days": ("🌞", "Star days", "days", (7, 30, 100, 300)),
    "goals": ("trophy", "Team", "family goals", (1, 4, 12, 30)),
}


def stars_for(level: int) -> int:
    """All the stars it takes to reach a level: 20 for level 2, then 10 more for each next one."""
    return 5 * (level - 1) * (level + 2)


def level_at(earned: int) -> int:
    level = 1
    while stars_for(level + 1) <= earned:
        level += 1
    return level


def stars_earned(db, child_id: int) -> int:
    """Jobs, routines, quests and manual awards, ever."""
    return db.execute(f"SELECT COALESCE(SUM(l.delta), 0) FROM ledger l WHERE l.child_id = ? AND ({EARNED} OR {AWARDED})",
                      (child_id,)).fetchone()[0]


def counts(db, child_id: int) -> dict[str, int]:
    """How often the child did what each badge counts."""
    def number(sql):
        return db.execute(sql, {"child": child_id}).fetchone()[0]

    goals = db.execute("SELECT * FROM family_goals g WHERE active = 1 AND EXISTS (SELECT 1 FROM ledger l "
                       "WHERE l.child_id = ? AND l.delta > 0 AND l.on_date BETWEEN g.starts_on AND g.ends_on)",
                       (child_id,)).fetchall()
    return {
        "steps": number("SELECT COUNT(*) FROM completions WHERE child_id = :child AND status = 'approved' AND step_id IS NOT NULL"),
        "on_time": number(f"SELECT COUNT(*) FROM ledger l WHERE l.child_id = :child AND l.kind = 'bonus' AND {rules.NOT_UNDONE}"),
        "jobs": number("SELECT COUNT(*) FROM completions WHERE child_id = :child AND status = 'approved' AND task_id IS NOT NULL"),
        "cheers": number(f"SELECT COALESCE(SUM(l.delta), 0) FROM ledger l WHERE l.child_id = :child AND {AWARDED}"),
        "days": number(f"SELECT COUNT(DISTINCT l.on_date) FROM ledger l WHERE l.child_id = :child AND {EARNED}"),
        "goals": sum(rules.goal_progress(db, g) >= g["target"] for g in goals),
    }


def badge(icon: str, name: str, unit: str, steps: tuple, count: int) -> dict:
    won = sum(count >= s for s in steps)
    target = steps[min(won, len(steps) - 1)]
    return {"icon": icon, "name": name, "unit": unit, "count": count, "target": target, "metal": METALS[won - 1] if won else None,
            "next": METALS[won] if won < len(METALS) else None, "percent": min(100, count * 100 // target)}


def badges(db, child_id: int) -> list[dict]:
    """The badges everyone has, then those for quests. Their number is for bronze."""
    result = [badge(*BADGES[key], count) for key, count in counts(db, child_id).items()]
    return result + [badge(b["icon"] or "🏅", b["name"], "quests", tuple(b["threshold"] * n for n in (1, 3, 10, 30)), b["done"])
                     for b in quests.badge_counts(db, child_id)]


def week(db, child_id: int, start) -> dict:
    """What the child did in the seven days from start. Stars as in "this week" on the board: without manual ones."""
    days = [start + timedelta(days=n) for n in range(7)]
    span = {"child": child_id, "first": days[0].isoformat(), "last": days[-1].isoformat()}

    def number(sql):
        return db.execute(sql + " BETWEEN :first AND :last", span).fetchone()[0]

    earned = dict(db.execute(f"SELECT l.on_date, SUM(l.delta) FROM ledger l WHERE l.child_id = :child AND {EARNED} "
                             "AND l.on_date BETWEEN :first AND :last GROUP BY l.on_date", span).fetchall())
    most = max(earned.values(), default=0) or 1
    return {
        "days": [{"name": f"{d:%a}", "on": d, "stars": earned.get(d.isoformat(), 0),
                  "percent": earned.get(d.isoformat(), 0) * 100 // most} for d in days],
        "stars": sum(earned.values()),
        "jobs": number("SELECT COUNT(*) FROM completions WHERE child_id = :child AND status = 'approved' AND step_id IS NULL AND on_date"),
        "steps": number("SELECT COUNT(*) FROM completions WHERE child_id = :child AND status = 'approved' AND step_id IS NOT NULL AND on_date"),
        "rewards": number(f"SELECT COUNT(*) FROM ledger l WHERE l.child_id = :child AND l.kind = 'reward' AND {rules.NOT_UNDONE} AND l.on_date"),
    }


def page(db, child, now) -> dict:
    """Everything the hero page shows."""
    earned = stars_earned(db, child["id"])
    level = level_at(earned)
    start, end = stars_for(level), stars_for(level + 1)
    start_on = rules.week_start(now.date(), int(get_setting(db, "week_start", "5")))
    gear = [{"level": at, "key": key, "name": name, "got": level >= at} for at, key, name in GEAR]
    parts = avatar.of(child) or avatar.clean({})
    return {
        "level": level, "rank": next(name for at, name in RANKS if level >= at), "earned": earned,
        "to_go": end - earned, "percent": (earned - start) * 100 // (end - start),
        "gear": gear, "next": next((g for g in gear if not g["got"]), None),
        "badges": badges(db, child["id"]),
        "today": now.date(), "week": week(db, child["id"], start_on), "last_week": week(db, child["id"], start_on - timedelta(days=7)),
        "picture": url_for("board.hero_picture", worn=sum(g["got"] for g in gear), v=current_app.config["BUILD"],
                           spec="-".join([child["color"], *(parts[p] for p in avatar.PARTS)])),
        "made": child["avatar"] is not None,
    }
