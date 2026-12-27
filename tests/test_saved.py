"""Saved jobs: put on the board when they are needed, and taken off again."""

import re
from datetime import date

import pytest
from conftest import DAY, at

from app.services import quests, rules, saved
from app.services.rules import RuleError

NEXT = date(2026, 12, 31)


@pytest.fixture
def parent(house):
    house.now = at(17)
    client = house.app.test_client()
    client.post("/admin/setup", data={"pin": "2468", "again": "2468"})
    return client


def save(house, title="Clear the table", points=5, minutes=None, category=None):
    return house.db.execute("INSERT INTO saved_jobs (title, points, minutes, category) VALUES (?, ?, ?, ?)",
                            (title, points, minutes, category)).lastrowid


def test_a_parent_saves_a_job_and_puts_it_up_for_two_children(house, parent):
    assert "Save a job" in parent.get("/admin").text
    form = {"title": "Tidy your room", "icon": "🧹", "points": "8", "minutes": "60"}
    assert "is empty" in parent.post("/admin/tasks/saved/new", data=form | {"title": ""}).text
    parent.post("/admin/tasks/saved/new", data=form)
    assert "Tidy your room" not in parent.get("/").text
    page = parent.post("/admin/tasks/saved/put-up", data={"job": 1, "children": ["1", "2"]}, follow_redirects=True).text
    assert "for Otis and Wren: Tidy your room" in page and page.count("Take off") == 2 and "until 6:00 pm" in page
    assert parent.get("/").text.count("Tidy your room") == 2
    assert "Tidy your room" not in parent.get("/admin/tasks").text  # that page is for the plan
    first = house.scalar("SELECT MIN(id) FROM tasks")
    tap = rules.tap_task(house.db, first, DAY, at(17, 30))
    assert [t["name"] for t in saved.on_board(house.db, at(17, 30))] == ["Wren"]
    rules.approve(house.db, tap, at(17, 31))
    assert house.balance(1) == 8
    house.now = at(9, day=NEXT)
    assert "Tidy your room" not in parent.get("/").text
    assert (house.balance(2), house.scalar("SELECT COUNT(*) FROM ledger")) == (0, 1)


def test_without_a_child_it_is_a_quest_for_the_first_who_takes_it(house, parent):
    save(house, minutes=30, category="helper")
    assert "whoever takes it first" in parent.post("/admin/tasks/saved/put-up", data={"job": 1}, follow_redirects=True).text
    quest = quests.on_board(house.db, at(17))[0]
    assert (quest["title"], quest["category"], quest["until"].hour, quest["until"].minute) == ("Clear the table", "helper", 17, 30)
    assert "Clear the table" not in parent.get("/admin/tasks/quests").text
    quests.take(house.db, quest["id"], 3, at(17, 5))
    house.now = at(17, 5)
    assert "Juniper took it" in parent.get("/admin").text
    rules.approve(house.db, quests.finish(house.db, 1, at(17, 10)), at(17, 11))
    assert house.balance(3) == 5 and not saved.on_board(house.db, at(17, 12))


def test_a_quest_nobody_takes_goes_away(house):
    job = save(house)
    saved.put_up(house.db, job, [], at(17))
    assert quests.on_board(house.db, at(23, 59)) and not quests.on_board(house.db, at(0, 2, NEXT))
    rules.sweep(house.db, at(9, day=NEXT))
    assert house.scalar("SELECT COUNT(*) FROM misses") + house.scalar("SELECT COUNT(*) FROM ledger") == 0


def test_two_parents_do_not_put_the_same_job_up_twice(house):
    job = save(house)
    saved.put_up(house.db, job, [1], at(12))
    assert saved.put_up(house.db, job, [1, 2], at(12))[0] == "On the board for Wren: Clear the table"
    with pytest.raises(RuleError, match="already"):
        saved.put_up(house.db, job, [1, 2], at(12))
    saved.put_up(house.db, job, [], at(12))
    with pytest.raises(RuleError, match="already"):
        saved.put_up(house.db, job, [], at(12))
    lunch = house.scalar("SELECT MIN(id) FROM tasks")
    rules.tap_task(house.db, lunch, DAY, at(12, 30))
    saved.put_up(house.db, job, [1], at(18))  # lunch is done, so dinner can follow
    assert len(saved.on_board(house.db, at(18))) == 3
    for wrong in ((99, []), (job, [99])):
        with pytest.raises(RuleError):
            saved.put_up(house.db, *wrong, at(18))


def test_a_wrong_tap_is_undone_but_a_done_job_stays(house, parent):
    save(house)
    page = parent.post("/admin/tasks/saved/put-up?from=list", data={"job": 1, "children": ["1", "2"]}, follow_redirects=True)
    assert page.request.path == "/admin/tasks/saved"
    undo = re.search(r'action="([^"]*take-off[^"]*task=1&amp;task=2[^"]*)"><button>Undo', page.text)[1].replace("&amp;", "&")
    page = parent.post(undo, follow_redirects=True)
    assert page.request.path == "/admin/tasks/saved" and "It is off the board" in page.text
    assert "Clear the table" not in parent.get("/").text
    _, (task,) = saved.put_up(house.db, 1, [1], at(17))
    rules.tap_task(house.db, task, DAY, at(17, 1))
    with pytest.raises(RuleError, match="done"):
        saved.take_off(house.db, [task], at(17, 2))
    other = house.task(1)
    with pytest.raises(RuleError):  # only jobs from the list
        saved.take_off(house.db, [other], at(17, 2))


def test_the_time_limit_ends_at_midnight_at_the_latest(house):
    job = save(house, minutes=30)
    _, (late,) = saved.put_up(house.db, job, [1], at(23, 45))
    assert house.scalar("SELECT due_time FROM tasks WHERE id = ?", late) is None
    _, (short,) = saved.put_up(house.db, job, [2], at(12, 0, second=20))
    assert house.scalar("SELECT due_time FROM tasks WHERE id = ?", short) == "12:31"
    assert not [t for t in saved.on_board(house.db, at(12, 33)) if t["id"] == short]


def test_a_saved_job_is_changed_and_leaves_the_list(house, parent):
    save(house)
    form = {"title": "Clear the dishes", "points": "6", "minutes": "45", "category": "helper"}
    parent.post("/admin/tasks/saved/1", data=form | {"active": "on"})
    page = parent.get("/admin/tasks/saved").text
    assert "Clear the dishes" in page and "45 minutes · badge: Helper" in page
    assert re.search(r'value="45" selected', parent.get("/admin/tasks/saved/1").text)
    parent.post("/admin/tasks/saved/1", data=form)
    assert "switched off" in parent.get("/admin/tasks/saved").text
    assert "Clear the dishes" not in parent.get("/admin").text
