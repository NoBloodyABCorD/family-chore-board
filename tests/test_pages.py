"""The pages: board refresh, PIN, forms and the setup file."""

import re
from datetime import date
from pathlib import Path

import pytest
from conftest import DAY, SETUP, at

from app import setup_file
from app.db import connect, prepare
from app.routes import admin
from app.services import board_view, rules

HTMX = {"HX-Request": "true"}
APP = Path(__file__).resolve().parent.parent / "app"


@pytest.fixture
def client(house):
    house.now = at(17)
    return house.app.test_client()


@pytest.fixture
def parent(client):
    admin._tries.clear()
    client.post("/admin/setup", data={"pin": "2468", "again": "2468"})
    return client


def text(response):
    return response.get_data(as_text=True)


# Board

def test_board_refresh_is_empty_until_something_changes(house, client):
    job = house.task(1)
    url = re.search(r'hx-get="(/board/live[^"]+)"', text(client.get("/"))).group(1).replace("&amp;", "&")
    assert client.get(url, headers=HTMX).status_code == 204
    rules.tap_task(house.db, job, DAY, at(17))
    assert "Waiting for a grown-up" in text(client.get(url, headers=HTMX))
    assert client.get("/board/live?build=old").headers["HX-Refresh"] == "true"


def test_tapping_works_with_and_without_htmx(house, client):
    first, second = house.task(1), house.task(1)
    on = DAY.isoformat()
    assert 'id="live"' in text(client.post(f"/tap/task/{first}", data={"on": on}, headers=HTMX))
    assert client.post(f"/tap/task/{second}", data={"on": on}).status_code == 303
    assert house.scalar("SELECT COUNT(*) FROM completions") == 2
    assert client.post(f"/tap/task/{second}").status_code == 400


def test_step_sheet_tells_the_board_to_refresh(house, client):
    routine, steps = house.bedtime()
    assert "0 of 4 steps done" in text(client.get(f"/routine/{routine}/2", headers=HTMX))
    response = client.post(f"/tap/step/{steps[0]}/2", data={"on": DAY.isoformat()}, headers=HTMX)
    assert "1 of 4 steps done" in text(response)
    assert response.headers["HX-Trigger"] == "board-changed"


def test_finished_jobs_are_one_tap_away(house, client):
    assert client.get("/finished/1").status_code == 404
    house.earn(1, 20, at(16))
    house.earn(1, 5, at(17))
    page = text(client.get("/"))
    assert page.count("done at") == 1 and "1 done" in page
    assert "load delay:61s" in page  # the board loads again when the newest one has faded
    assert "done at 4:00 pm" in text(client.get("/finished/1", headers=HTMX))
    house.now = at(17, 2)
    page = text(client.get("/"))
    assert "done at" not in page and "All done for today!" in page and "load delay" not in page


def test_reward_request_reaches_the_parents(house, client):
    house.earn(1, 20, at(9))
    assert "disabled" not in text(client.get("/prizes/1/1")) and "disabled" in text(client.get("/prizes/2/1"))
    client.post("/reward/1/request", data={"child_id": 1}, headers=HTMX)
    client.post("/reward/1/request", data={"child_id": 2}, headers=HTMX)
    assert [r["child_id"] for r in house.db.execute("SELECT * FROM redemptions")] == [1]


def test_a_goal_opens_its_jar(house, client):
    assert 'href="/goal/1"' in text(client.get("/"))
    jar = text(client.get("/goal/1", headers=HTMX))
    assert "Movie trip" in jar and "no stars yet" in jar and "<html" not in jar
    assert "<html" in text(client.get("/goal/1")) and client.get("/goal/99").status_code == 404


def test_a_childs_stars_open_the_prizes(house, client):
    house.earn(1, 20, at(9))
    board = text(client.get("/"))
    assert 'href="/prizes/1"' in board and "Game time" not in board  # the rewards are not on the board
    mine, other = (text(client.get(f"/prizes/{child}", headers=HTMX)) for child in (1, 2))
    assert "you can ask!" in mine and "<html" not in mine and "to go" in other
    assert "<html" in text(client.get("/prizes/1"))
    assert client.get("/prizes/99").status_code == client.get("/prizes/1/99").status_code == 404
    asked = text(client.post("/reward/1/request", data={"child_id": 1}, headers=HTMX))
    assert "<span>asked</span>" in asked and 'class="ware asked just"' in asked  # the board, and the prizes again
    assert client.post("/reward/1/request", data={"back": 1}).headers["Location"] == "/prizes/1"
    house.db.execute("UPDATE rewards SET active = 0")
    house.db.commit()
    board = text(client.get("/"))
    assert "/prizes/" not in board and "to spend" in board


def test_children_take_back_a_job_and_a_request(house, client):
    job, on = house.task(1), DAY.isoformat()
    board = text(client.post(f"/tap/task/{job}", data={"on": on}, headers=HTMX))
    assert 'hx-post="/tap/1/back"' in board
    assert "Waiting for a grown-up" in text(client.post("/tap/1/back", headers=HTMX))  # a double tap
    house.now = at(17, 1)
    assert "Waiting for a grown-up" not in text(client.post("/tap/1/back", headers=HTMX))
    assert client.post("/tap/1/back").status_code == 303

    meal, _, some = house.meal()
    client.post(f"/tap/task/{meal}", data={"on": on, "option": some})
    assert 'action="/tap/2/back"' in text(client.get(f"/job/{meal}"))
    client.post("/tap/2/back")
    assert house.scalar("SELECT COUNT(*) FROM completions WHERE status = 'pending'") == 0

    house.earn(1, 20, at(16))
    client.post("/reward/1/request", data={"child_id": 1})
    assert 'name="back" value="1"' in text(client.get("/prizes/1/1"))
    client.post("/reward/1/request", data={"back": 1})
    assert "<span>asked</span>" not in text(client.get("/")) and rules.available(house.db, 1) == 20
    client.post("/reward/1/request", data={"child_id": 1})
    assert "<span>asked</span>" in text(client.get("/"))


def test_titles_are_escaped(house, client):
    house.task(1, title="<script>alert(1)</script>", icon="<b>")
    page = text(client.get("/"))
    assert "<script>alert" not in page and "<b></span>" not in page


def test_posts_from_other_sites_are_refused(client):
    assert client.post("/tap/task/1", data={"on": "2026-12-30"}, headers={"Origin": "http://evil.example"}).status_code == 403


def test_no_page_or_stylesheet_loads_anything_from_outside(client):
    for path in [*APP.glob("templates/**/*.html"), *APP.glob("static/css/**/*.css")]:
        assert not re.search(r"https?://|//[a-z]", path.read_text(encoding="utf-8")), path
    assert "default-src 'self'" in client.get("/").headers["Content-Security-Policy"]


# PIN

def test_every_parent_page_needs_the_pin(house, parent):
    stranger = house.app.test_client()
    for rule in house.app.url_map.iter_rules():
        if rule.endpoint.startswith("admin.") and rule.endpoint not in ("admin.setup", "admin.login"):
            url = re.sub(r"<any\((\w+)[^>]*>", r"\1", rule.rule)
            url = re.sub(r"<[^>]*>", "1", url)
            method = "POST" if "POST" in rule.methods else "GET"
            assert stranger.open(url, method=method).headers.get("Location") == "/admin/login", url


def test_the_pin_can_only_be_set_once(house, parent):
    stranger = house.app.test_client()
    stranger.post("/admin/setup", data={"pin": "1111", "again": "1111"})
    assert stranger.get("/admin").status_code == 302
    assert parent.get("/admin").status_code == 200


def test_wrong_pins_are_throttled(house, parent):
    child = house.app.test_client()
    for _ in range(5):
        assert child.post("/admin/login", data={"pin": "0000"}).status_code == 200
    assert child.post("/admin/login", data={"pin": "2468"}).status_code == 429
    admin._tries.clear()
    assert child.post("/admin/login", data={"pin": "2468"}).headers["Location"] == "/admin"


def test_a_session_ends_when_idle_or_when_the_pin_is_reset(house, parent, monkeypatch):
    later = admin.time.time() + 601
    monkeypatch.setattr(admin.time, "time", lambda: later)
    assert parent.get("/admin").headers["Location"] == "/admin/login"
    parent.post("/admin/login", data={"pin": "2468", "keep": "on"})
    monkeypatch.setattr(admin.time, "time", lambda: later + 86400)
    assert parent.get("/admin").status_code == 200
    house.app.test_cli_runner().invoke(args=["reset-pin"])
    assert parent.get("/admin").headers["Location"] == "/admin/setup"


# Parent pages

def job_form(**changes):
    return {"title": "Feed the cat", "icon": "🐱", "children": ["1", "3"], "kind": "chore", "days": ["0", "2"],
            "points": "4", "due_time": "18:00", "requires_approval": "on"} | changes


def test_a_job_is_added_for_each_child_and_edited(house, parent):
    parent.post("/admin/tasks/new", data=job_form())
    rows = house.db.execute("SELECT * FROM tasks").fetchall()
    assert [(r["child_id"], r["points"], r["miss_penalty"]) for r in rows] == [(1, 4, 0), (3, 4, 0)]
    assert "Feed the cat" in text(parent.get("/admin/tasks"))
    assert 'value="18:00"' in text(parent.get("/admin/tasks/1"))

    house.now = at(19)
    parent.post("/admin/tasks/1", data=job_form(points="6", active="on"))
    assert house.scalar("SELECT active_from FROM tasks WHERE id = 1") == rules.to_utc(at(17))  # same schedule
    parent.post("/admin/tasks/1", data=job_form(due_time="17:30", active="on"))
    assert house.scalar("SELECT active_from FROM tasks WHERE id = 1") == rules.to_utc(at(19))


@pytest.mark.parametrize("changes, message", [
    ({"title": " "}, "The name is empty"),
    ({"children": []}, "at least one child"),
    ({"days": []}, "at least one day"),
    ({"points": "-1"}, "whole number"),
    ({"quick_bonus": "5"}, "needs a time to finish before"),
    ({"quick_bonus": "5", "quick_until": "19:00"}, "cannot end after the due time"),
    ({"miss_penalty": "3", "due_time": ""}, "needs a due time"),
    ({"kind": "oneoff", "due_date": "soon"}, "Choose a date"),
])
def test_job_mistakes_are_explained(house, parent, changes, message):
    assert message in text(parent.post("/admin/tasks/new", data=job_form(**changes)))
    assert house.scalar("SELECT COUNT(*) FROM tasks") == 0


def routine_form(steps, **changes):
    return {"title": "Bedtime", "children": ["1", "2"], "days": ["2"], "active": "on",
            "step_order": [s[0] for s in steps], "step_id": [s[1] for s in steps], "step_title": [s[2] for s in steps],
            "step_icon": [""] * len(steps), "step_points": ["1"] * len(steps)} | changes


def test_a_routine_is_added_reordered_and_shortened(house, parent):
    parent.post("/admin/routines/new", data=routine_form([("1", "", "Teeth"), ("2", "", "Pajamas"), ("3", "", "Story")]))
    parent.post("/admin/routines/1", data=routine_form([("2", "1", "Teeth"), ("1", "2", "Pajamas"), ("3", "3", ""), ("4", "", "Hug")]))
    steps = house.db.execute("SELECT id, title FROM routine_steps WHERE active = 1 ORDER BY sort").fetchall()
    assert [tuple(s) for s in steps] == [(2, "Pajamas"), (1, "Teeth"), (4, "Hug")]
    assert parent.get("/admin/routines/1").status_code == 200
    assert "Add at least one step" in text(parent.post("/admin/routines/new", data=routine_form([])))


def test_parents_approve_award_and_undo(house, parent):
    tap = rules.tap_task(house.db, house.task(1), DAY, at(17))
    assert f"/admin/approve/{tap}" in text(parent.get("/admin"))
    parent.post(f"/admin/approve/{tap}")
    parent.post("/admin/adjust", data={"child_id": 1, "preset": "1|Kind words"})
    parent.post("/admin/adjust", data={"child_id": 1, "stars": "3", "reason": "Shouting", "sign": "minus"})
    assert house.balance(1) == 8
    page = text(parent.get("/admin/ledger?child=1"))
    assert page.count(">Undo<") == 4  # each line, and the message about the approval
    parent.post("/admin/ledger/2/undo", data={"child": 1})
    assert house.balance(1) == 7


def test_an_approval_can_be_undone_right_away_or_from_the_history(house, parent):
    rules.tap_task(house.db, house.task(1, title="Fold <socks>"), DAY, at(17))
    page = text(parent.post("/admin/approve/1", follow_redirects=True))
    assert "Approved for Otis: Fold &lt;socks&gt;" in page and 'action="/admin/approve/1/undo"' in page
    page = text(parent.post("/admin/approve/1/undo", follow_redirects=True))
    assert "waiting for you again" in page and "/admin/approve/2" in page and house.balance(1) == 0
    parent.post("/admin/approve/2")
    rules.adjust(house.db, 1, -4, "Spilled", at(17))
    assert 'action="/admin/approve/2/undo"' in text(parent.get("/admin/ledger?child=1"))
    assert "4 of its 10 stars were already spent, so 6 came off." in text(
        parent.post("/admin/approve/2/undo", follow_redirects=True))
    house.earn(1, 15, at(17))
    rules.request_reward(house.db, 1, 1, at(17))
    page = text(parent.post("/admin/redemption/1/approve", follow_redirects=True))
    assert "Approved for Otis: Game time" in page and house.balance(1) == 0
    parent.post("/admin/redemption/1/undo")
    assert house.balance(1) == 15 and "/admin/redemption/2/approve" in text(parent.get("/admin"))


def picked_child(page):
    return re.findall(r'name="child_id" value="(\d)" checked', page)


@pytest.mark.parametrize("changes, message", [
    ({"reason": " "}, "Please give a reason."),
    ({"stars": ""}, "Choose how many stars."),
    ({"stars": "1001"}, "more than 1000 stars"),
    ({"sign": "minus"}, "There are no stars to take away."),
    ({"child_id": ""}, "Choose a child first."),
])
def test_a_mistake_keeps_the_rest_of_the_stars_form(house, parent, changes, message):
    sent = {"child_id": "2", "stars": "2", "reason": "Raked <leaves>", "sign": "plus"} | changes
    response = parent.post("/admin/adjust", data=sent)
    assert response.headers["Location"] == "/admin#adjust"
    page = text(parent.get("/admin"))
    assert message in page and "<details open>" in page
    assert picked_child(page) == [c for c in [sent["child_id"]] if c]
    assert f'max="1000" value="{sent["stars"]}"' in page
    assert ('value="Raked &lt;leaves&gt;"' in page) == ("reason" not in changes)
    assert house.scalar("SELECT COUNT(*) FROM ledger") == 0
    again = text(parent.get("/admin"))  # shown once, then the form is empty again
    assert message not in again and not picked_child(again) and "<details open>" not in again


def test_every_mistake_in_the_stars_form_is_shown_at_once(parent):
    parent.post("/admin/adjust", data={"sign": "plus"})
    assert text(parent.get("/admin")).count('class="wrong"') == 3


def test_the_enter_key_adds_the_typed_stars_not_a_preset(parent):
    form = text(parent.get("/admin")).split('action="/admin/adjust"')[1]
    assert re.search(r"<button[^>]*>", form).group().startswith('<button name="sign" value="plus"')


def test_a_wrong_pin_keeps_the_stay_signed_in_tick(house, parent):
    stranger = house.app.test_client()
    assert 'name="keep" checked' in text(stranger.post("/admin/login", data={"pin": "0000", "keep": "on"}))
    assert 'name="keep" checked' not in text(stranger.post("/admin/login", data={"pin": "0000"}))


def test_late_rejection_is_announced_and_days_off_work(house, parent):
    tap = rules.tap_task(house.db, house.task(1, due_time="17:30"), DAY, at(17))
    assert "Not done yet" in text(parent.get("/admin"))
    house.now = at(18)
    assert "counts as missed" in text(parent.get("/admin"))
    parent.post(f"/admin/reject/{tap}")
    assert "no stars lost" in text(parent.get("/admin"))
    parent.post("/admin/skip-day", data={"on_date": DAY.isoformat(), "reason": "sick"})
    assert "Day off today" in text(parent.get("/"))
    parent.post(f"/admin/skip-day/{DAY}/remove")
    assert "Day off today" not in text(parent.get("/"))


# Kinds of day

def test_the_usual_week_is_set_for_each_child(house, parent):
    assert "Set the usual week" in text(parent.get("/admin"))
    assert "School day" not in text(parent.get("/"))
    parent.post("/admin/week", data={"school-1": ["0", "1", "2"], "daycare-3": ["2"]})
    board = text(parent.get("/"))
    assert board.count("School day") == 1 and board.count("Daycare day") == 1
    assert text(parent.get("/admin/week")).count(" checked") == 4
    page = text(parent.post("/admin/week", data={"school-1": ["2"], "daycare-1": ["2", "3"]}))
    assert "Otis: choose school or daycare for Wed." in page and page.count(" checked") == 3
    assert house.scalar("SELECT COUNT(*) FROM child_week") == 4


def test_a_week_can_be_changed_for_several_children_and_put_back(house, parent):
    parent.post("/admin/week", data={"school-1": ["0", "1", "2"], "school-2": ["0"]})
    page = text(parent.get("/admin"))
    assert 'value="2027-01-04 2027-01-10"' in page and "Next week · Jan 4 to Jan 10" in page
    parent.post("/admin/day-change", data={"children": ["1", "2"], "day_type": "home", "days": "2027-01-04 2027-01-10"})
    parent.post("/admin/day-change", data={"children": ["1"], "day_type": "home", "days": "2026-12-30 2026-12-30",
                                           "first_on": "2026-12-31"})
    kinds = [rules.day_type(house.db, 1, date(2027, 1, d)) for d in (4, 6, 11)]
    assert kinds == ["home", "home", "school"] and rules.day_type(house.db, 1, DAY) == "school"
    page = text(parent.get("/admin"))
    assert "<b>Otis, Wren</b>" in page and "Mon Jan 4 to Sun Jan 10" in page
    parent.post("/admin/day-change/remove", data={"id": ["1", "2"]})
    assert rules.day_type(house.db, 1, date(2027, 1, 4)) == "school"
    for wrong in ({"days": "2027-01-04 2027-01-10"}, {"children": ["1"], "first_on": "2027-01-04", "last_on": "2027-01-02"}):
        parent.post("/admin/day-change", data={"day_type": "home"} | wrong)
    assert house.scalar("SELECT COUNT(*) FROM day_changes") == 1


def test_kinds_of_day_are_saved_and_a_copy_starts_from_the_original(house, parent):
    parent.post("/admin/tasks/new", data=job_form(day_types=["school", "daycare"], days=[str(d) for d in range(7)]))
    assert house.scalar("SELECT day_types FROM tasks WHERE id = 1") == "school,daycare"
    assert "school days and daycare days" in text(parent.get("/admin/tasks"))
    parent.post("/admin/tasks/1", data=job_form(day_types=["school", "daycare", "home"], active="on"))
    assert house.scalar("SELECT day_types FROM tasks WHERE id = 1") is None

    parent.post("/admin/routines/new", data=routine_form([("1", "", "Teeth")], day_types=["school"]))
    copy = text(parent.get("/admin/routines/new?copy=1"))
    assert 'value="Teeth"' in copy and 'name="step_id" value="1"' not in copy
    assert 'value="Feed the cat"' in text(parent.get("/admin/tasks/new?copy=1"))
    parent.post("/admin/routines/new?copy=1", data=routine_form([("1", "", "Bath")], day_types=["home"]))
    assert [tuple(r) for r in house.db.execute("SELECT r.day_types, s.title FROM routines r JOIN routine_steps s "
                                               "ON s.routine_id = r.id")] == [("school", "Teeth"), ("home", "Bath")]


CHOICES = {"option_order": ["1", "2", ""], "option_id": ["", "", ""], "option_title": ["Ate all", "Ate some", ""],
           "option_icon": ["", "🥄", ""], "option_points": ["5", "2", "1"]}


def test_a_job_with_choices_from_the_form_to_the_stars(house, parent):
    parent.post("/admin/tasks/new", data=job_form(title="Dinner", points="9", **CHOICES))
    assert [tuple(r) for r in house.db.execute("SELECT task_id, title, points FROM task_options")] == [
        (1, "Ate all", 5), (1, "Ate some", 2), (2, "Ate all", 5), (2, "Ate some", 2)]
    assert house.scalar("SELECT points FROM tasks WHERE id = 1") == 5
    assert "Ate all or Ate some" in text(parent.get("/admin/tasks"))

    on = DAY.isoformat()
    assert 'href="/job/1"' in text(parent.get("/")) and "pick one" in text(parent.get("/job/1", headers=HTMX))
    board = text(parent.post("/tap/task/1", data={"on": on, "option": 2}, headers=HTMX))
    assert "Ate some · Waiting for a grown-up" in board and 'hx-swap-oob="innerHTML"' in board
    assert "until a grown-up says yes" in text(parent.get("/job/1"))
    assert "Dinner: Ate some" in text(parent.get("/admin"))
    parent.post("/admin/approve/1")
    assert "Dinner: Ate some" in text(parent.get("/admin/ledger?child=1"))
    assert "Ate some · done at" in text(parent.get("/"))
    assert parent.get("/job/1").status_code == 404 and house.balance(1) == 2


EXTRAS = {"extra_order": ["1", "2"], "extra_id": ["", ""], "extra_title": ["Dishes away", "No complaints"],
          "extra_icon": ["", "😊"], "extra_points": ["2", "1"]}


def test_extras_from_the_form_to_the_stars(house, parent):
    at_once = {k: v for k, v in job_form(**EXTRAS).items() if k != "requires_approval"}
    assert "needs a parent" in text(parent.post("/admin/tasks/new", data=at_once))
    parent.post("/admin/tasks/new", data=job_form(title="Dinner", **CHOICES, **EXTRAS))
    assert "+2 Dishes away" in text(parent.get("/admin/tasks"))
    assert 'value="No complaints"' in text(parent.get("/admin/tasks/new?copy=1"))

    on = {"on": DAY.isoformat()}
    assert "/tap/extra/" not in text(parent.get("/job/1", headers=HTMX))  # first the job, then the extras
    answer = parent.post("/tap/task/1", data=on | {"option": 1}, headers=HTMX)
    assert "/tap/extra/1/1/add" in text(answer) and answer.headers["HX-Trigger"] == "board-changed"
    parent.post("/tap/extra/1/1/add", data=on, headers=HTMX)
    assert "/tap/extra/1/1/remove" in text(parent.post("/tap/extra/1/2/add", data=on, headers=HTMX))
    assert parent.post("/tap/extra/1/2/add", data=on).status_code == 303
    page = text(parent.get("/admin"))
    tap = re.search(r'id="approve-(\d+)"', page).group(1)
    assert page.count('name="extras"') == 2 and "didn't tick this" not in page
    page = text(parent.post(f"/admin/approve/{tap}", data={"with_extras": "1", "extras": ["1"]}, follow_redirects=True))
    assert "Dinner: Ate all + Dishes away" in page and house.balance(1) == 7
    parent.post(f"/admin/approve/{tap}/undo")
    page = text(parent.get("/admin"))
    assert re.search(r'value="1" checked', page) and not re.search(r'name="extras" value="2" checked', page)


def test_choices_are_changed_removed_and_copied(house, parent):
    parent.post("/admin/tasks/new", data=job_form(**CHOICES))
    copy = text(parent.get("/admin/tasks/new?copy=1"))
    assert 'value="Ate some"' in copy
    assert "at least two choices" in text(parent.post("/admin/tasks/1", data=job_form(
        **CHOICES | {"option_title": ["Ate all", "", ""]})))
    parent.post("/admin/tasks/1", data=job_form(active="on", **CHOICES | {
        "option_order": ["2", "1", ""], "option_id": ["1", "2", ""], "option_points": ["6", "3", "1"]}))
    assert [tuple(o)[:1] + (o["points"],) for o in rules.task_options(house.db, 1)] == [(2, 3), (1, 6)]
    parent.post("/admin/tasks/1", data=job_form(active="on"))
    assert rules.task_options(house.db, 1) == [] and len(rules.task_options(house.db, 2)) == 2


# Setup file

def test_the_last_reading_of_a_changed_setup_keeps_history(house):
    house.earn(1, 5, at(9))
    changed = SETUP.replace('"Otis"', '"Oti"').replace("target = 500", "target = 300").replace("Game time", "Candy")
    (house.folder / "setup.toml").write_text(changed[:changed.index("[[children]]\nid = 3")] +
                                             changed[changed.index("[goal]"):], encoding="utf-8")
    house.now = at(12)
    house.restart(reread=True)
    assert [r["name"] for r in house.db.execute("SELECT name FROM children WHERE active = 1")] == ["Oti", "Wren"]
    assert [r["title"] for r in house.db.execute("SELECT title FROM rewards WHERE active = 1")] == ["Candy"]
    assert (house.balance(1), rules.running_goals(house.db, at(12))[0]["target"], house.goal(at(12))) == (5, 300, 5)
    assert house.scalar("SELECT COUNT(*) FROM family_goals") == 1


def test_a_new_week_day_does_not_change_goals_that_ended(house):
    house.now = at(8, day=date(2027, 1, 6))
    (house.folder / "setup.toml").write_text(SETUP.replace("target = 500", "target = 300"), encoding="utf-8")
    house.restart(reread=True)
    assert [r["target"] for r in house.db.execute("SELECT target FROM family_goals ORDER BY starts_on")] == [500, 300]


GOALS = """
[[goals]]
title = "Movie trip"
target = 300
[[goals.tiers]]
title = "Arcade money"
icon = "arcade"
target = 400
[[goals]]
title = "Camping"
target = 1500
starts = 2026-12-28
ends = 2027-01-31
"""


def test_goals_can_be_added_changed_and_removed_without_losing_stars(house):
    house.earn(1, 5, at(9))
    one = SETUP.replace('[goal]\ntitle = "Movie trip"\ntarget = 500\n', "")
    for goals, expected in (
        (GOALS, [("Movie trip", 300, 5), ("Camping", 1500, 5)]),
        (GOALS.replace("1500", "900").replace("01-31", "02-28"), [("Movie trip", 300, 5), ("Camping", 900, 5)]),
        ("", []),
        (GOALS, [("Movie trip", 300, 5), ("Camping", 1500, 5)]),
    ):
        (house.folder / "setup.toml").write_text(one + goals, encoding="utf-8")
        house.now = at(12)
        house.restart(reread=True)
        assert [(g["title"], g["target"], rules.goal_progress(house.db, g))
                for g in rules.running_goals(house.db, at(12))] == expected
    assert house.scalar("SELECT COUNT(*) FROM family_goals") == 2
    page = text(house.app.test_client().get("/"))
    assert "Arcade money" in page and "32 days" in page and "by January 31" in page


def test_a_restart_after_the_weekly_reset_keeps_a_longer_goal(house):
    setup = SETUP.replace('[goal]\ntitle = "Movie trip"\ntarget = 500\n', "") + GOALS
    (house.folder / "setup.toml").write_text(setup, encoding="utf-8")
    house.restart(reread=True)
    house.earn(1, 40, at(9))
    house.now = at(8, day=date(2027, 1, 2))  # Saturday, a new goal week
    house.restart(reread=True)
    assert [(g["title"], rules.goal_progress(house.db, g)) for g in rules.running_goals(house.db, house.now)] == \
        [("Movie trip", 0), ("Camping", 40)]
    assert house.balance(1) == 40


VERSION_10 = """
        ALTER TABLE routines DROP COLUMN from_time;"""
VERSION_9 = VERSION_10 + """
        DROP INDEX one_task_tap;
        ALTER TABLE completions DROP COLUMN nth;
        CREATE UNIQUE INDEX one_task_tap ON completions(task_id, on_date) WHERE task_id IS NOT NULL AND status <> 'rejected';
        ALTER TABLE tasks DROP COLUMN happens;"""
VERSION_8 = VERSION_9 + """
        ALTER TABLE perks DROP COLUMN refill;
        DROP TABLE perk_uses;
        CREATE TABLE perks_given (perk_id INTEGER NOT NULL, child_id INTEGER NOT NULL, given_at TEXT NOT NULL, PRIMARY KEY (perk_id, child_id));"""
VERSION_7 = VERSION_8 + """
        DROP TABLE completion_extras;
        DROP TABLE task_extras;"""
VERSION_6 = VERSION_7 + """
        ALTER TABLE tasks DROP COLUMN saved_job_id;
        DROP TABLE saved_jobs;"""
VERSION_5 = VERSION_6 + """
        ALTER TABLE tasks DROP COLUMN from_time;
        DROP INDEX one_live_claim;
        ALTER TABLE quest_claims DROP COLUMN on_date;
        CREATE UNIQUE INDEX one_live_claim ON quest_claims(quest_id, child_id) WHERE released_at IS NULL;"""
VERSION_4 = VERSION_5 + """
        ALTER TABLE children DROP COLUMN hero_theme;
        DROP TABLE hero_targets;
        DROP TABLE hero_rests;
        DROP TABLE perks_given;
        DROP TABLE perks;"""
VERSION_3 = VERSION_4 + """
ALTER TABLE completions DROP COLUMN option_id;
        DROP TABLE task_options;"""
VERSION_2 = VERSION_3 + """
        ALTER TABLE tasks DROP COLUMN day_types;
        ALTER TABLE routines DROP COLUMN day_types;
        DROP TABLE child_week;
        DROP TABLE day_changes;"""


def test_a_version_3_file_keeps_its_waiting_jobs(house):
    job = house.task(1, title="Lunch")
    tap = rules.tap_task(house.db, job, DAY, at(12))
    house.db.executescript(VERSION_3 + "PRAGMA user_version = 3;")
    house.now = at(13)
    house.restart()
    rules.approve(house.db, tap, at(13))
    assert house.balance(1) == 10


def test_a_version_2_file_is_upgraded_and_shows_the_same_board(house):
    house.earn(1, 5, at(9))
    house.task(2, title="Feed the cat")
    house.bedtime()
    before = board_view.kids(house.db, at(12))
    house.db.executescript(VERSION_2 + "PRAGMA user_version = 2;")
    house.now = at(12)
    house.restart()
    assert house.scalar("PRAGMA user_version") == 11
    assert board_view.kids(house.db, at(12)) == before
    fresh = {r["name"]: re.sub(r"\s+|--.*", "", r["sql"]) for r in connect_new(house.folder / "new.db")}
    for table in ("task_extras", "completion_extras", "saved_jobs", "one_live_claim", "one_task_tap", "child_week", "day_changes", "task_options", "hero_targets", "hero_rests", "perks", "perk_uses"):
        assert re.sub(r"\s+", "", house.scalar("SELECT sql FROM sqlite_master WHERE name = ?", table)) == fresh[table]


def connect_new(path):
    db = connect(path)
    prepare(db)
    rows = db.execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL").fetchall()
    db.close()
    return rows


def test_a_version_1_file_is_upgraded_and_keeps_its_stars(house):
    """The columns and index as version 1 had them, with a week that ended."""
    house.earn(1, 5, at(9))
    house.db.executescript("""
        ALTER TABLE family_goals DROP COLUMN tiers;
        """ + VERSION_2 + """
        INSERT INTO family_goals (title, target, starts_on, ends_on, repeats_weekly)
          VALUES ('Movie trip', 450, '2026-12-19', '2026-12-25', 1);
        CREATE UNIQUE INDEX one_goal_per_start ON family_goals(starts_on) WHERE active = 1;
        PRAGMA user_version = 1;""")
    house.now = at(12)
    house.restart()
    assert house.scalar("PRAGMA user_version") == 11
    assert (house.balance(1), house.goal(at(12)), rules.running_goals(house.db, at(12))[0]["target"]) == (5, 5, 500)
    rules.sweep(house.db, at(8, day=date(2027, 1, 2)))
    assert house.scalar("SELECT COUNT(*) FROM family_goals") == 3
    copy = connect(house.folder / "chores-before-version-11.db")
    assert copy.execute("PRAGMA user_version").fetchone()[0] == 1
    assert copy.execute("SELECT SUM(delta) FROM ledger").fetchone()[0] == 5
    copy.close()


@pytest.mark.parametrize("bad, message", [
    ("family_name = ", "cannot be read"),
    ('timezone = "Mars/Base"', "timezone"),
    ('[[children]]\nname = "Otis"', "needs an id"),
    ('[[rewards]]\ntitle = "Candy"\ncost = 0', "at least 1"),
    ('gaols = 5', "unknown setting gaols"),
    ('goals = 5', "goals as"),
    ('[[goals]]\ntitle = "Trip"\ntarget = 9\nend = 2027-01-31', "unknown setting end"),
    ('[[goals]]\ntitle = "Trip"\ntarget = 9\nends = 2027-01-31', "both starts and ends"),
    ('[[goals]]\ntitle = "Trip"\ntarget = 9\nstarts = "soon"\nends = "later"', "without quotes"),
    ('[[goals]]\ntitle = "Trip"\ntarget = 9\n[[goals.tiers]]\ntitle = "Snacks"\ntarget = 9', "above 9"),
])
def test_setup_mistakes_are_explained(tmp_path, bad, message):
    (tmp_path / "setup.toml").write_text(bad, encoding="utf-8")
    with pytest.raises(setup_file.SetupError, match=message):
        setup_file.load(tmp_path / "setup.toml")


def test_the_app_starts_without_a_setup_file(house, tmp_path):
    house.folder = tmp_path / "new"
    house.restart()
    assert "Nobody is here yet" in text(house.app.test_client().get("/"))


def test_the_demo_seeds_and_opens(tmp_path):
    from datetime import UTC, datetime

    from app import create_app
    from scripts.seed_demo import seed
    clock = lambda: datetime(2027, 1, 7, 22, 40, tzinfo=UTC)
    seed(tmp_path / "demo", clock)
    client = create_app({"DATA_DIR": tmp_path / "demo", "UTCNOW": clock}).test_client()
    assert "Maple House" in text(client.get("/"))


def test_a_version_8_file_gets_good_days_for_its_perks(house):
    house.db.execute("INSERT INTO perks (title, level) VALUES ('Movie', 2), ('Dinner', 3), ('Late', 5), ('Picnic', 7), ('Outing', 10), ('Fort', 15), ('Family day', 20)")
    house.db.executescript(VERSION_8 + "INSERT INTO perks_given VALUES (1, 2, '2026-12-28T20:00:00+00:00'); PRAGMA user_version = 8;")
    house.restart()
    assert [r["refill"] for r in house.db.execute("SELECT refill FROM perks ORDER BY id")] == [None] * 4 + [60, 90, 180]
    assert [tuple(r) for r in house.db.execute("SELECT perk_id, child_id, first, given_at FROM perk_uses")] == [(1, 2, 1, "2026-12-28T20:00:00+00:00")]
