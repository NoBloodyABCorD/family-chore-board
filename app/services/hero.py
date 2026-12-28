"""A child's hero page: a level, gear, pets and places, badges, and the perks parents give for a level.

All but the choices people make follows from the ledger and the approved taps, so whatever is undone there no longer
counts here. A level never drops for spending, misses or stars a parent takes away, and pets and places stay.
Gear wears out without good days: see hearts().
"""

from datetime import date, timedelta

from flask import current_app, url_for

from ..db import get_setting, set_setting, write
from . import avatar, quests, rules

EARNED = f"(l.kind IN ('earn','bonus','quest') AND {rules.NOT_UNDONE})"
AWARDED = f"(l.kind = 'adjustment' AND l.delta > 0 AND l.ref_type IS NULL AND {rules.NOT_UNDONE})"

# What a hero gets, and at which level. Gear wears out, the rest stays. The pictures are in templates/_gear.html.
GEAR = ((2, "back"), (3, "feet"), (5, "left"), (7, "right"), (13, "head"), (25, "wings"))
WORLD = ((10, "pet"), (16, "home"), (20, "palace"), (30, "bigpet"))
# Themes a child can pick, from which level, and what the pieces are called in them.
# A theme can bring its pieces in its own order, with a "gear" or "world" of its own. Gear keeps the levels above, so that
# a child has the same number of pieces in every theme.
THEMES = {
    "knight": {"name": "Knight", "icon": "🏰", "level": 1, "pieces": {
        "back": "Cape", "feet": "Boots", "left": "Shield", "right": "Star wand", "head": "Helmet", "wings": "Wings",
        "pet": "Owl", "home": "Tower", "palace": "Castle", "bigpet": "Dragon"}},
    "pirate": {"name": "Pirate", "icon": "🦜", "level": 1, "pieces": {
        "back": "Coat", "feet": "Sea boots", "left": "Ship's wheel", "right": "Spyglass", "head": "Pirate hat", "wings": "Sail wings",
        "pet": "Parrot", "home": "Lighthouse", "palace": "Ship", "bigpet": "Octopus"}},
    "forest": {"name": "Magic forest", "icon": "🍄", "level": 1, "pieces": {
        "back": "Leaf cape", "feet": "Elf boots", "left": "Firefly lantern", "right": "Crystal staff", "head": "Antler crown", "wings": "Butterfly wings",
        "pet": "Fox", "home": "Mushroom house", "palace": "Tree house", "bigpet": "Unicorn"}},
    "fox": {"name": "Fox", "icon": "🦊", "level": 1, "pieces": {
        "back": "Fox tail", "feet": "Paw boots", "left": "Paw shield", "right": "Moon staff", "head": "Fox ears", "wings": "Leaf wings",
        "pet": "Fox cub", "home": "Fox den", "palace": "Fox castle", "bigpet": "Snow fox"},
        "gear": ((2, "back"), (3, "head"), (5, "feet"), (7, "left"), (13, "right"), (25, "wings")),
        "world": ((4, "pet"), (10, "home"), (20, "palace"), (30, "bigpet"))},
    "neon": {"name": "Neon city", "icon": "🌃", "level": 1, "pieces": {
        "back": "Glow coat", "feet": "Rocket boots", "left": "Light shield", "right": "Light staff", "head": "Visor", "wings": "Jet wings",
        "pet": "Robot cat", "home": "Neon tower", "palace": "Sky city", "bigpet": "Big robot"}},
    "dino": {"name": "Dinosaur", "icon": "🌋", "level": 4, "pieces": {
        "back": "Dino tail", "feet": "Dino feet", "left": "Fossil shield", "right": "Big bone", "head": "Dino hood", "wings": "Glider wings",
        "pet": "Baby dino", "home": "Cave", "palace": "Volcano", "bigpet": "Long neck"}},
    "robot": {"name": "Robot", "icon": "🤖", "level": 6, "pieces": {
        "back": "Jet pack", "feet": "Iron boots", "left": "Gear shield", "right": "Big wrench", "head": "Robot helmet", "wings": "Propellers",
        "pet": "Robot dog", "home": "Workshop", "palace": "Rocket", "bigpet": "Robot dino"}},
    "space": {"name": "Space", "icon": "🚀", "level": 9, "pieces": {
        "back": "Space pack", "feet": "Moon boots", "left": "Planet shield", "right": "Star flag", "head": "Space helmet", "wings": "Solar wings",
        "pet": "Little alien", "home": "Moon base", "palace": "Space station", "bigpet": "Star whale"}},
    "super": {"name": "Superhero", "icon": "💥", "level": 12, "pieces": {
        "back": "Hero cape", "feet": "Hero boots", "left": "Power burst", "right": "Star lamp", "head": "Mask", "wings": "Fire wings",
        "pet": "Super hamster", "home": "Hero tower", "palace": "Cloud base", "bigpet": "Super elephant"}},
}
HEARTS = 7
GOOD_DAY = 10  # stars, until a parent sets another number for a child
LOOK_BACK = 60  # days; hearts from before that make no difference any more
PICK_DAYS = 7  # good days until the next small perk, until a parent sets another number
RANK_LEVELS = (1, 5, 10, 20, 30)
RANKS = {
    "knight": ("Squire", "Shield Bearer", "Knight", "Champion", "Castle Legend"),
    "pirate": ("Deckhand", "Lookout", "First Mate", "Captain", "Sea Legend"),
    "forest": ("Seedling", "Forest Scout", "Leaf Ranger", "Forest Guardian", "Forest Legend"),
    "neon": ("Spark", "Glow Runner", "Light Rider", "City Guardian", "Neon Legend"),
    "fox": ("Fox Kit", "Trail Fox", "Clever Fox", "Moon Fox", "Fox Legend"),
    "dino": ("Hatchling", "Dino Scout", "Bone Hunter", "Dino Rider", "Dino Legend"),
    "robot": ("Little Bolt", "Gear Helper", "Inventor", "Robot Captain", "Robot Legend"),
    "space": ("Cadet", "Pilot", "Astronaut", "Star Captain", "Space Legend"),
    "super": ("Sidekick", "Rising Hero", "Superhero", "Mega Hero", "Super Legend"),
}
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


def stars_earned(db, child_id: int, before: str = "9999") -> int:
    """Jobs, routines, quests and manual awards, ever, or those that came in before a time."""
    return db.execute(f"SELECT COALESCE(SUM(l.delta), 0) FROM ledger l WHERE l.child_id = ? AND ({EARNED} OR {AWARDED}) "
                      "AND l.created_at < ?", (child_id, before)).fetchone()[0]


def start(db, today: date) -> None:
    """Days before heroes existed in this home are not held against anyone."""
    if get_setting(db, "heroes_since") is None:
        set_setting(db, "heroes_since", today.isoformat())


def target(db, child_id: int, on: date) -> int:
    row = db.execute("SELECT stars FROM hero_targets WHERE child_id = ? AND from_on <= ? ORDER BY from_on DESC LIMIT 1",
                     (child_id, on.isoformat())).fetchone()
    return row["stars"] if row else GOOD_DAY


def _day_stars(db, child_id: int) -> dict[str, int]:
    return dict(db.execute(
        f"SELECT l.on_date, SUM(l.delta) FROM ledger l WHERE l.child_id = ? AND l.kind <> 'reward' "
        f"AND l.ref_type IS NOT 'ledger' AND {rules.NOT_UNDONE} GROUP BY l.on_date", (child_id,)).fetchall())


def hearts(db, child_id: int, today: date) -> dict:
    """A good day gives two hearts back, any other day takes one. Today only counts once it is good.

    Behaviour counts: stars a parent takes away and missed jobs lower a day's stars, spending does not.
    Days off, days the child is sick or away, and days without any job or routine take nothing."""
    stars = _day_stars(db, child_id)
    first = max(get_setting(db, "heroes_since", today.isoformat()), min(stars, default=today.isoformat()),
                (today - timedelta(days=LOOK_BACK)).isoformat())
    left, on = HEARTS, date.fromisoformat(first)
    while on <= today:
        if stars.get(on.isoformat(), 0) >= target(db, child_id, on):
            left = min(HEARTS, left + 2)
        elif on < today and not _rests(db, child_id, on):
            left = max(0, left - 1)
        on += timedelta(days=1)
    return {"left": left, "today": max(0, stars.get(today.isoformat(), 0)), "target": target(db, child_id, today)}


def _rests(db, child_id: int, on: date) -> bool:
    return (rules.is_skip_day(db, on)
            or db.execute("SELECT 1 FROM hero_rests WHERE child_id = ? AND ? BETWEEN first_on AND last_on",
                          (child_id, on.isoformat())).fetchone() is not None
            or not (any(t["child_id"] == child_id for t in rules.scheduled_tasks(db, on))
                    or rules.scheduled_routines(db, on, child_id)))


def pieces_of(theme: str) -> tuple:
    """The gear, then the pets and places of a theme, each with its level, lowest first."""
    return THEMES[theme].get("gear", GEAR), THEMES[theme].get("world", WORLD)


def fresh(owned: int, left: int) -> int:
    """How many pieces of gear still work. From 3 hearts up all do; below, the newest go first, and at 0 none is left."""
    return min(owned, -(-owned * left // 3)) if left > 0 else 0


def good_days(db, child_id: int, after: date, today: date) -> int:
    """How many good days there were since a day, which does not count itself. Today counts once it is good."""
    stars = _day_stars(db, child_id)
    targets = db.execute("SELECT from_on, stars FROM hero_targets WHERE child_id = ? ORDER BY from_on", (child_id,)).fetchall()
    days = ((after + timedelta(days=n)).isoformat() for n in range(1, (today - after).days + 1))
    return sum(stars.get(on, 0) >= next((t["stars"] for t in reversed(targets) if t["from_on"] <= on), GOOD_DAY) for on in days)


def pick_days(db) -> int:
    return int(get_setting(db, "perk_pick_days", str(PICK_DAYS)))


def small_pick(db, child_id: int, now) -> dict | None:
    """The pick all small perks share. It fills from the last one given; before that, from the very first small perk,
    so that a new level never empties it. None as long as the child had no small perk."""
    since = db.execute("SELECT COALESCE(MAX(given_at) FILTER (WHERE NOT first), MIN(given_at)) FROM perk_uses "
                       "WHERE child_id = ? AND perk_id IN (SELECT id FROM perks WHERE refill IS NULL)", (child_id,)).fetchone()[0]
    return _filled(db, child_id, since, pick_days(db), now) if since else None


def _filled(db, child_id: int, given_at: str, need: int, now) -> dict:
    have = min(need, good_days(db, child_id, rules.from_utc(given_at, now).date(), now.date()))
    return {"have": have, "need": need, "full": have >= need}


def perks(db, child_id: int, level: int, now) -> list[dict]:
    """Every perk with its state for a child: later, ready (the first one, for reaching the level), open (can be picked),
    picked (waits for a parent), resting (fills up with good days) or given (does not come back)."""
    small, result = small_pick(db, child_id, now), []
    for p in db.execute("SELECT p.*, (SELECT MAX(given_at) FROM perk_uses u WHERE u.perk_id = p.id AND u.child_id = :child) AS last, "
                        "EXISTS (SELECT 1 FROM perk_uses u WHERE u.perk_id = p.id AND u.child_id = :child AND u.given_at IS NULL) AS asked "
                        "FROM perks p WHERE p.active = 1 OR last IS NOT NULL ORDER BY p.level, p.id", {"child": child_id}):
        fill = None
        if not p["active"] or p["last"] and p["refill"] == 0:
            state = "given"
        elif level < p["level"]:
            state = "later"
        elif not p["last"]:
            state = "ready"
        else:
            fill = small if p["refill"] is None else _filled(db, child_id, p["last"], p["refill"], now)
            state = "picked" if p["asked"] else "open" if fill["full"] else "resting"
        result.append(dict(p, icon=p["icon"] or "🎁", state=state, fill=fill, small=p["refill"] is None))
    return result


def _perk(db, perk_id: int, child_id: int, now, *states) -> dict:
    perk = next((p for p in perks(db, child_id, level_at(stars_earned(db, child_id)), now) if p["id"] == perk_id), None)
    if not perk or perk["state"] not in states:
        raise rules.RuleError("That perk is not waiting any more.")
    return perk


def pick_perk(db, perk_id: int, child_id: int, now) -> None:
    """The child wants this one. Another small one that still waits makes room for it."""
    with write(db):
        # A small perk can be picked while another one waits, because both use the same pick.
        if _perk(db, perk_id, child_id, now, "open")["small"]:
            db.execute("DELETE FROM perk_uses WHERE child_id = ? AND given_at IS NULL AND perk_id IN (SELECT id FROM perks WHERE refill IS NULL)",
                       (child_id,))
        db.execute("INSERT INTO perk_uses (perk_id, child_id) VALUES (?, ?)", (perk_id, child_id))


def drop_pick(db, perk_id: int, child_id: int, now) -> None:
    """The child thought again, or a parent said not now. The pick stays full."""
    with write(db):
        _perk(db, perk_id, child_id, now, "picked")
        db.execute("DELETE FROM perk_uses WHERE perk_id = ? AND child_id = ? AND given_at IS NULL", (perk_id, child_id))


def give_perk(db, perk_id: int, child_id: int, now) -> dict:
    """Filling up starts here, so a parent who is late costs the child nothing twice."""
    with write(db):
        perk = _perk(db, perk_id, child_id, now, "ready", "picked")
        if perk["state"] == "ready":
            use = db.execute("INSERT INTO perk_uses (perk_id, child_id, first, given_at) VALUES (?, ?, 1, ?)",
                             (perk_id, child_id, rules.to_utc(now))).lastrowid
        else:
            use = db.execute("UPDATE perk_uses SET given_at = ? WHERE perk_id = ? AND child_id = ? AND given_at IS NULL RETURNING id",
                             (rules.to_utc(now), perk_id, child_id)).fetchone()["id"]
        return {"use": use, "title": perk["title"], "name": db.execute("SELECT name FROM children WHERE id = ?", (child_id,)).fetchone()["name"]}


def undo_perk(db, use_id: int, now) -> None:
    """It waits for a parent again, if nothing was picked or given since."""
    with write(db):
        use = db.execute("SELECT u.*, p.refill FROM perk_uses u JOIN perks p ON p.id = u.perk_id WHERE u.id = ? AND u.given_at IS NOT NULL",
                         (use_id,)).fetchone()
        if not use or db.execute("SELECT 1 FROM perk_uses u JOIN perks p ON p.id = u.perk_id WHERE u.child_id = ? AND u.id > ? AND NOT u.first "
                                 "AND (u.perk_id = ? OR p.refill IS NULL AND ? IS NULL)",
                                 (use["child_id"], use_id, use["perk_id"], use["refill"])).fetchone():
            raise rules.RuleError("That can't be undone any more.")
        db.execute("DELETE FROM perk_uses WHERE id = ?" if use["first"] else "UPDATE perk_uses SET given_at = NULL WHERE id = ?", (use_id,))


def pick_theme(db, child_id: int, theme: str) -> None:
    if theme not in THEMES or level_at(stars_earned(db, child_id)) < THEMES[theme]["level"]:
        raise rules.RuleError("That theme is not open yet.")
    db.execute("UPDATE children SET hero_theme = ? WHERE id = ? AND active = 1", (theme, child_id))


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
    theme = child["hero_theme"] if child["hero_theme"] in THEMES else "knight"
    energy = hearts(db, child["id"], now.date())
    gear, world = pieces_of(theme)
    owned = sum(level >= at for at, _ in gear)
    working, soon = fresh(owned, energy["left"]), fresh(owned, energy["left"] - 2)

    def pieces(kinds):
        return [{"level": at, "key": key, "name": THEMES[theme]["pieces"][key], "state": "got" if level >= at else "later"}
                for at, key in kinds]
    gear, world = pieces(gear), pieces(world)
    for number, piece in enumerate(gear[:owned]):
        piece["state"] = "worn-out" if number >= working else "tired" if number >= soon else "got"
    for kind in (gear, world):
        coming = next((p for p in kind if p["state"] == "later"), None)
        if coming:
            coming["state"] = "next"
    coming = min((p for p in gear + world if p["level"] > level), key=lambda p: p["level"], default=None)
    parts = avatar.of(child) or avatar.clean({})
    midnight = rules.to_utc(now.replace(hour=0, minute=0, second=0, microsecond=0))
    return {
        "level": level, "new_level": level > level_at(stars_earned(db, child["id"], midnight)), "rank": RANKS[theme][sum(level >= at for at in RANK_LEVELS) - 1], "earned": earned,
        "to_go": end - earned, "percent": (earned - start) * 100 // (end - start),
        "gear": gear, "world": world, "next": coming, "theme": theme, "hearts": energy, "all_hearts": HEARTS,
        "themes": [dict(t, key=key, open=level >= t["level"]) for key, t in THEMES.items()],
        "perks": perks(db, child["id"], level, now), "pick": small_pick(db, child["id"], now),
        "badges": badges(db, child["id"]),
        "today": now.date(), "week": week(db, child["id"], start_on), "last_week": week(db, child["id"], start_on - timedelta(days=7)),
        "picture": url_for("board.hero_picture", theme=theme, worn=working,
                           world=sum(p["state"] == "got" for p in world), v=current_app.config["BUILD"],
                           spec="-".join([child["color"], *(parts[p] for p in avatar.PARTS)])),
        "made": child["avatar"] is not None,
    }
