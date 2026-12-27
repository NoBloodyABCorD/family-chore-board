"""Children, rewards, goals and settings on the parent pages, and the first setup."""

import json
import re
from datetime import date

import pytest

from app.db import get_db, get_setting
from app.routes import admin
from app.services import board_view, rules, theme
from conftest import DAY, SETUP, House, at


@pytest.fixture
def parent(house):
    house.now = at(12)
    return sign_up(house)


def sign_up(house):
    admin._tries.clear()
    client = house.app.test_client()
    client.post("/admin/setup", data={"pin": "2468", "again": "2468"})
    return client


def text(response):
    return response.get_data(as_text=True)


def names(house):
    return [k["name"] for k in board_view.children(house.db)]


# Children

def test_a_child_is_added_renamed_and_moved(house, parent):
    assert parent.post("/admin/children", data={"name": " Ivy "}).headers["Location"] == "/admin/children/4"
    assert house.db.execute("SELECT color FROM children WHERE id = 4").fetchone()["color"] == "teal"  # nobody has it yet
    parent.post("/admin/children/4", data={"name": "Ivy Mae", "color": "green"})
    parent.post("/admin/children/4/up")
    parent.post("/admin/children/1/up")  # already first
    parent.post("/admin/children/1/down")
    assert names(house) == ["Wren", "Otis", "Ivy Mae", "Juniper"]
    parent.post("/admin/children", data={"name": "  "})
    parent.post("/admin/children/1", data={"name": " ", "color": "blue"})
    assert names(house) == ["Wren", "Otis", "Ivy Mae", "Juniper"]
    house.restart()
    assert names(house) == ["Wren", "Otis", "Ivy Mae", "Juniper"]


def test_a_hidden_child_keeps_everything_and_misses_nothing(house, parent):
    house.earn(1, 8, at(10))
    house.task(1, title="Sweep", due_time="18:00", miss_penalty=3)
    routine, _ = house.bedtime(children=(1, 2))
    parent.post("/admin/children/1/hide")
    assert names(house) == ["Wren", "Juniper"] and 'id="kid-1"' not in text(parent.get("/"))
    assert "Bring back" in text(parent.get("/admin/children")) and parent.get("/admin/children/1").status_code == 404
    # A parent changes the shared routine meanwhile.
    form = {"title": "Bedtime", "days": [str(d) for d in range(7)], "children": ["2"], "active": "1", "step_order": ["1"],
            "step_id": [""], "step_icon": [""], "step_title": ["Teeth"], "step_points": ["1"]}
    parent.post(f"/admin/routines/{routine}", data=form)

    house.now = at(12, day=date(2027, 1, 4))
    parent.post("/admin/children/1/show")
    parent.get("/")
    assert names(house) == ["Wren", "Juniper", "Otis"]
    assert (house.balance(1), house.scalar("SELECT COUNT(*) FROM misses")) == (8, 0)
    assert len(rules.scheduled_routines(house.db, house.now.date(), 1)) == 1
    assert [tuple(r) for r in house.db.execute("SELECT first_on, last_on FROM hero_rests")] == [("2026-12-30", "2027-01-04")]
    house.now = at(19, day=date(2027, 1, 4))
    parent.get("/")
    assert house.balance(1) == 5  # from here on it counts again


# Rewards

def test_a_reward_is_added_changed_moved_and_switched_off(house, parent):
    parent.post("/admin/rewards/new", data={"title": "Pizza night", "icon": "pizza", "cost": "40", "big_goal": "on"})
    parent.post("/admin/rewards/2/up")
    shop = "SELECT title, icon, cost, big_goal FROM rewards WHERE active = 1 ORDER BY sort, id"
    assert [tuple(r) for r in house.db.execute(shop)] == [("Pizza night", "pizza", 40, 1), ("Game time", None, 15, 0)]
    house.earn(1, 50, at(10))
    rules.request_reward(house.db, 2, 1, at(11))
    parent.post("/admin/rewards/2", data={"title": "Pizza", "icon": "pizza", "icon_other": "🍕", "cost": "60"})
    assert house.db.execute("SELECT cost FROM redemptions").fetchone()["cost"] == 40
    assert [r["title"] for r in house.db.execute(shop)] == ["Game time"]
    assert "Pizza" not in text(parent.get("/")) and "switched off" in text(parent.get("/admin/rewards"))
    assert "🍕" in text(parent.get("/admin/rewards/2"))  # not one of the pictures, so it is added to them
    house.restart()
    assert [r["title"] for r in house.db.execute(shop)] == ["Game time"]


@pytest.mark.parametrize("changes, message", [
    ({"title": " "}, "name is empty"), ({"cost": "0"}, "from 1 to 1000"), ({"cost": "ten"}, "from 1 to 1000"),
    ({"title": "Game time"}, "already a reward")])
def test_reward_mistakes_are_explained(house, parent, changes, message):
    assert message in text(parent.post("/admin/rewards/new", data={"title": "Candy", "cost": "10"} | changes))
    assert house.scalar("SELECT COUNT(*) FROM rewards") == 1


# Goals

def goal_form(**changes):
    return {"title": "Camping", "icon": "tent", "target": "1500", "when": "dates", "starts_on": "2026-12-28",
            "ends_on": "2027-01-31", "tier_title": ["Kayaks", "", "Campfire"], "tier_icon": ["", "", "🔥"],
            "tier_points": ["2500", "", "2000"]} | changes


def test_goals_are_added_and_changed_without_losing_stars(house, parent):
    house.earn(1, 5, at(9))
    parent.post("/admin/goals/new", data=goal_form())
    weekly, camping = rules.running_goals(house.db, at(12))
    assert [t["title"] for t in rules.goal_tiers(camping)] == ["Camping", "Campfire", "Kayaks"]
    assert rules.goal_progress(house.db, camping) == 5
    parent.post(f"/admin/goals/{weekly['id']}", data={"title": "Zoo trip", "target": "200", "when": "weekly", "active": "on"})
    page = text(parent.get("/"))
    assert "Zoo trip" in page and "Movie trip" not in page and "Campfire" in page

    house.now = at(12, day=date(2027, 1, 2))  # a new week
    parent.get("/")
    goals = house.db.execute("SELECT title, starts_on, target FROM family_goals WHERE repeats_weekly = 1").fetchall()
    assert [tuple(g) for g in goals] == [("Zoo trip", "2027-01-02", 200)]
    assert parent.get(f"/admin/goals/{weekly['id']}").status_code == 404  # that week is over


def test_a_goal_switched_off_for_weeks_comes_back_in_the_current_week(house, parent):
    form = {"title": "Movie trip", "target": "500", "when": "weekly"}
    parent.post("/admin/goals/1", data=form)
    assert rules.running_goals(house.db, at(12)) == []
    house.now = at(12, day=date(2027, 1, 20))
    assert "switched off" in text(parent.get("/admin/rewards"))
    parent.post("/admin/goals/1", data=form | {"active": "on"})
    assert [(g["starts_on"], g["ends_on"]) for g in rules.running_goals(house.db, house.now)] == [("2027-01-16", "2027-01-22")]


@pytest.mark.parametrize("changes, message", [
    ({"title": ""}, "name is empty"), ({"target": "0"}, "from 1 to 100000"), ({"ends_on": ""}, "Choose a last day"),
    ({"ends_on": "2026-12-01"}, "before the first day"), ({"starts_on": "2026-12-01", "ends_on": "2026-12-20"}, "already passed"),
    ({"tier_points": ["1500", "", "2000"]}, "more stars than the goal"),
    ({"tier_points": ["2000", "", "2000"]}, "not the same number"), ({"tier_points": ["", "", "2000"]}, "stars for Kayaks")])
def test_goal_mistakes_are_explained(house, parent, changes, message):
    page = text(parent.post("/admin/goals/new", data=goal_form(**changes)))
    assert message in page and "Campfire" in page  # what was typed is still there
    assert house.scalar("SELECT COUNT(*) FROM family_goals") == 1


# Settings

def settings_form(**changes):
    return {"family_name": "New House", "timezone": "Europe/London", "week_start": "0", "season": "spring", "hemisphere": "north",
            "latitude": "", "longitude": "", "preset_label": ["Kind words", "Shouting", ""], "preset_stars": ["2", "-1", ""]} | changes


def test_settings_apply_at_once_and_outlive_a_restart(house, parent):
    house.earn(1, 5, at(9))
    assert parent.post("/admin/settings", data=settings_form()).status_code == 303
    house.restart()
    for app in (parent, house.app.test_client()):
        page = text(app.get("/"))
        assert "New House" in page and "season-spring" in page and re.search(r'class="clock t">5:00<', page)  # noon in New York
    assert json.loads(get_setting(house.db, "award_presets")) == [{"label": "Kind words", "delta": 2}, {"label": "Shouting", "delta": -1}]
    goal, = rules.running_goals(house.db, at(12))
    assert (goal["starts_on"], goal["ends_on"]) == ("2026-12-28", "2027-01-03") and rules.goal_progress(house.db, goal) == 5
    assert "Kind words" in text(parent.get("/admin/settings"))


def test_another_time_zone_does_not_cost_stars(house, parent):
    house.earn(1, 9, at(9))
    house.task(1, due_time="15:00", miss_penalty=3)
    parent.post("/admin/settings", data=settings_form())  # there it is already 5 pm
    parent.get("/")
    assert house.balance(1) == 9


@pytest.mark.parametrize("changes, message", [
    ({"family_name": ""}, "name on the board is empty"), ({"timezone": "Mars/Base"}, "Choose a time zone"),
    ({"live_weather": "on"}, "needs a latitude"), ({"latitude": "nan"}, "between -90 and 90"),
    ({"preset_stars": ["0", "-1", ""]}, "Kind words: choose how many")])
def test_settings_mistakes_are_explained(house, parent, changes, message):
    assert message in text(parent.post("/admin/settings", data=settings_form(**changes)))
    assert get_setting(house.db, "family_name") == "Test House"


# The first setup

START = {"family_name": "Maple House", "timezone": "America/Chicago", "child_name": ["Theo", "", "Maya"],
         "child_color": ["blue", "teal", "pink"]}


def test_a_new_install_is_set_up_in_the_browser(tmp_path):
    house = House(tmp_path / "new", at(12))
    with house.app.app_context():
        house.db = get_db()
        assert 'href="/admin"' in text(house.app.test_client().get("/"))
        client = sign_up(house)
        assert client.get("/admin").headers["Location"] == "/admin/start"
        assert "Choose a time zone" in text(client.post("/admin/start", data=START | {"timezone": ""}))
        assert "at least one child" in text(client.post("/admin/start", data=START | {"child_name": ["", "", ""]}))
        assert client.post("/admin/start", data=START).headers["Location"] == "/admin"
        assert "Next steps" in text(client.get("/admin"))
        page = text(client.get("/"))
        assert "Maple House" in page and "Theo" in page and re.search(r'class="clock t">11:00<', page)
        assert client.get("/admin/start").headers["Location"] == "/admin"
        (house.folder / "setup.toml").write_text(SETUP, encoding="utf-8")  # too late to matter
        house.restart()
        assert names(house) == ["Theo", "Maya"]


# The setup file

def test_the_setup_file_is_read_once(house, parent):
    parent.post("/admin/children/1", data={"name": "Oti", "color": "blue"})
    parent.post("/admin/rewards/1", data={"title": "Game time", "cost": "20", "active": "on"})
    (house.folder / "setup.toml").write_text("not even toml", encoding="utf-8")
    house.restart()
    assert names(house)[0] == "Oti" and house.scalar("SELECT cost FROM rewards") == 20


def test_an_older_install_reads_its_file_one_last_time(house, parent):
    house.earn(1, 5, at(9))
    (house.folder / "setup.toml").write_text(SETUP.replace("cost = 15", "cost = 12"), encoding="utf-8")
    house.restart(reread=True)
    assert house.scalar("SELECT cost FROM rewards") == 12 and house.balance(1) == 5
    (house.folder / "setup.toml").unlink()
    house.restart()
    assert names(house) == ["Otis", "Wren", "Juniper"] and theme.settings(house.db)["season"] == "auto"
    assert rules.running_goals(house.db, at(12, day=DAY))[0]["title"] == "Movie trip"
