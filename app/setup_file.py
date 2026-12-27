"""Reads data/setup.toml: the family, the shared goals, the rewards and the award buttons.

The file is optional and read once, at the first start. An install from before the parent pages could change
these things has read it many times, so apply() also updates what is already there."""

import json
import tomllib
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .db import set_setting, write
from .services import avatar, theme
from .services.rules import week_start

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


class SetupError(Exception):
    """setup.toml has a mistake. The message says what to change."""


def load(path: Path) -> dict:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise SetupError(f"{path.name} cannot be read: {error}") from None

    def need(ok, message):
        if not ok:
            raise SetupError(f"{path.name}: {message}")

    def is_text(value):
        return isinstance(value, str) and value.strip()

    def is_number(value):
        return type(value) is int

    known = {"family_name", "timezone", "week_start", "children", "goal", "goals", "rewards", "award_presets", "look"}
    need(not data.keys() - known, f"unknown setting {', '.join(sorted(data.keys() - known))}")
    need(is_text(data.setdefault("family_name", "Our family")), "family_name must be text")
    try:
        ZoneInfo(data.setdefault("timezone", "UTC"))
    except Exception:
        need(False, f"timezone {data['timezone']!r} is not a tz database name such as \"Europe/London\"")
    need(data.setdefault("week_start", "saturday") in WEEKDAYS, f"week_start must be one of {', '.join(WEEKDAYS)}")

    for key in ("children", "goals", "rewards", "award_presets"):
        need(isinstance(data.setdefault(key, []), list), f"write {key} as [[{key}]] blocks")
    for child in data["children"]:
        need(is_number(child.get("id")) and child["id"] > 0, "every child needs an id such as 1")
        need(is_text(child.get("name")), f"child {child['id']} needs a name")
        need(child.setdefault("color", "blue") in avatar.COLORS,
             f"color must be one of {', '.join(avatar.COLORS)}")
    need(len({c["id"] for c in data["children"]}) == len(data["children"]), "two children have the same id")

    for reward in data["rewards"]:
        need(is_text(reward.get("title")), "every reward needs a title")
        need(is_number(reward.get("cost")) and reward["cost"] > 0,
             f"reward {reward['title']!r} needs a cost of at least 1")
    need(len({r["title"] for r in data["rewards"]}) == len(data["rewards"]), "two rewards have the same title")

    for preset in data["award_presets"]:
        need(is_text(preset.get("label")), "every award preset needs a label")
        need(is_number(preset.get("stars")) and preset["stars"], f"preset {preset['label']!r} needs stars, not 0")

    need(isinstance(data.get("look", {}), dict), "write look as a [look] block")
    look = data["look"] = theme.DEFAULTS | data.get("look", {})
    need(not look.keys() - theme.DEFAULTS.keys(),
         f"unknown setting in [look]: {', '.join(sorted(look.keys() - theme.DEFAULTS.keys()))}")
    seasons = ("auto", "off", *theme.SEASONS)
    need(look["season"] in seasons, f"season must be one of {', '.join(seasons)}")
    need(look["hemisphere"] in ("north", "south"), "hemisphere must be north or south")
    need(isinstance(look["live_weather"], bool), "live_weather must be true or false")
    if look["live_weather"]:
        for key, limit in (("latitude", 90), ("longitude", 180)):
            need(type(look[key]) in (int, float) and abs(look[key]) <= limit,
                 f"live_weather needs a {key} between -{limit} and {limit}")

    if "goal" in data:  # one weekly goal, as the file was first written
        need(isinstance(data["goal"], dict), "write goal as a [goal] block")
        data["goals"].insert(0, data.pop("goal"))
    for goal in data["goals"]:
        need(is_text(goal.get("title")), "every goal needs a title")
        name = f"goal {goal['title']!r}"
        unknown = goal.keys() - {"title", "icon", "target", "starts", "ends", "tiers"}
        need(not unknown, f"{name} has an unknown setting {', '.join(sorted(unknown))}")
        need(is_number(goal.get("target")) and goal["target"] > 0, f"{name} needs a target of at least 1")
        need(("starts" in goal) == ("ends" in goal), f"{name} needs both starts and ends, or neither to repeat every week")
        if "ends" in goal:
            need(type(goal["starts"]) is date and type(goal["ends"]) is date,
                 f"{name}: write starts and ends as dates without quotes, such as 2027-01-31")
            need(goal["starts"] <= goal["ends"], f"{name} ends before it starts")
        need(isinstance(goal.setdefault("tiers", []), list), f"{name}: write tiers as [[goals.tiers]] blocks")
        below = goal["target"]
        for tier in goal["tiers"]:
            need(isinstance(tier, dict) and is_text(tier.get("title")), f"every tier of {name} needs a title")
            need(is_number(tier.get("target")) and tier["target"] > below,
                 f"tier {tier['title']!r} of {name} needs a target above {below}")
            below = tier["target"]
    need(len({g["title"] for g in data["goals"]}) == len(data["goals"]), "two goals have the same title")
    return data


def apply(db, data: dict, now: datetime) -> None:
    """Nothing is deleted: what is no longer in the file is switched off and keeps its history."""
    with write(db):
        set_setting(db, "setup_read", "1")
        first_weekday = WEEKDAYS.index(data["week_start"])
        set_setting(db, "family_name", data["family_name"])
        set_setting(db, "timezone", data["timezone"])
        set_setting(db, "week_start", str(first_weekday))
        set_setting(db, "award_presets", json.dumps(
            [{"label": p["label"], "delta": p["stars"]} for p in data["award_presets"]]))

        set_setting(db, "look", json.dumps(data["look"]))

        db.execute("UPDATE children SET active = 0")
        for sort, c in enumerate(data["children"]):
            # Once a parent has made the child's figure, the colour they picked with it stays.
            db.execute("INSERT INTO children (id, name, color, sort) VALUES (?, ?, ?, ?) ON CONFLICT (id) DO UPDATE "
                       "SET name = excluded.name, sort = excluded.sort, active = 1, "
                       "color = CASE WHEN avatar IS NULL THEN excluded.color ELSE color END",
                       (c["id"], c["name"], c["color"], sort))

        db.execute("UPDATE rewards SET active = 0")
        for sort, r in enumerate(data["rewards"]):
            db.execute("INSERT INTO rewards (title, icon, cost, description, big_goal, sort) VALUES (?, ?, ?, ?, ?, ?) "
                       "ON CONFLICT (title) DO UPDATE SET icon = excluded.icon, cost = excluded.cost, "
                       "description = excluded.description, big_goal = excluded.big_goal, sort = excluded.sort, active = 1",
                       (r["title"], r.get("icon"), r["cost"], r.get("description"), bool(r.get("big_goal")), sort))

        _apply_goals(db, data["goals"], week_start(now.date(), first_weekday), now)


def _apply_goals(db, goals: list[dict], week, now) -> None:
    """Update the goals that are running or still to come. Weeks that have ended keep the target they had."""
    db.execute("UPDATE family_goals SET repeats_weekly = 0")
    db.execute("UPDATE family_goals SET active = 0 WHERE ends_on >= ?", (now.date().isoformat(),))
    for goal in goals:
        weekly = "starts" not in goal
        starts = week if weekly else goal["starts"]
        ends = week + timedelta(days=6) if weekly else goal["ends"]
        tiers = json.dumps([{"title": t["title"], "icon": t.get("icon"), "target": t["target"]} for t in goal["tiers"]])
        values = (goal.get("icon"), goal["target"], tiers, ends.isoformat(), weekly, goal["title"], starts.isoformat())
        cursor = db.execute("UPDATE family_goals SET icon = ?, target = ?, tiers = ?, ends_on = ?, repeats_weekly = ?, "
                            "active = 1 WHERE id = (SELECT MAX(id) FROM family_goals WHERE title = ? AND starts_on = ?)",
                            values)
        if not cursor.rowcount:
            db.execute("INSERT INTO family_goals (icon, target, tiers, ends_on, repeats_weekly, title, starts_on) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?)", values)
