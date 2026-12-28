"""Jobs and routines that come onto the board later in the day."""

import pytest
from conftest import DAY, at

from app.services import board_view, rules
from app.services.rules import RuleError


@pytest.fixture
def parent(house):
    house.now = at(7)
    client = house.app.test_client()
    client.post("/admin/setup", data={"pin": "2468", "again": "2468"})
    return client


def titles(house, now):
    return [t["title"] for t in board_view.kids(house.db, now)[0]["tiles"]]


def test_dinner_and_bedtime_wait_for_their_time(house):
    house.task(1, title="Breakfast", due_time="10:00")
    house.task(1, title="Dinner", from_time="17:00", due_time="19:30")
    house.bedtime(from_time="18:30")
    assert titles(house, at(8)) == ["Breakfast"]
    assert "Dinner" not in titles(house, at(16, 59, second=59))
    assert titles(house, at(17)) == ["Breakfast", "Dinner"]
    assert titles(house, at(18, 30)) == ["Breakfast", "Dinner", "Bedtime"]


def test_nothing_can_be_tapped_before_its_time(house):
    dinner = house.task(1, from_time="17:00")
    _, steps = house.bedtime(from_time="18:30")
    with pytest.raises(RuleError):
        rules.tap_task(house.db, dinner, DAY, at(16, 59))
    with pytest.raises(RuleError):
        rules.tap_step(house.db, steps[0], 1, DAY, at(18, 29))
    rules.tap_task(house.db, dinner, DAY, at(17))  # on the minute, as the board shows it
    rules.tap_step(house.db, steps[0], 1, DAY, at(18, 30))


def test_what_was_tapped_stays_when_the_time_is_moved_later(house):
    job = house.task(1, title="Dinner", from_time="16:00")
    routine, steps = house.bedtime(from_time="16:00")
    rules.tap_task(house.db, job, DAY, at(16))
    rules.tap_step(house.db, steps[0], 1, DAY, at(16))
    house.db.execute("UPDATE tasks SET from_time = '18:00'")
    house.db.execute("UPDATE routines SET from_time = '18:00'")
    assert titles(house, at(16, 5)) == ["Dinner", "Bedtime"]
    rules.tap_step(house.db, steps[1], 1, DAY, at(16, 5))


def test_a_job_that_was_late_to_show_can_still_be_missed(house):
    house.task(1, title="Dinner", from_time="17:00", due_time="19:30")
    rules.sweep(house.db, at(20))
    assert house.scalar("SELECT COUNT(*) FROM misses") == 1


def test_the_board_says_when_there_is_more(house):
    page = house.app.test_client().get
    breakfast = house.task(1, title="Breakfast")
    house.task(1, title="Dinner", from_time="17:00")
    house.now = at(8)
    assert "More at" not in page("/").text
    rules.approve(house.db, rules.tap_task(house.db, breakfast, DAY, at(8)), at(8))
    house.now = at(9)
    assert "All done for now!" in page("/").text and "More at 5:00 pm" in page("/").text
    assert "All done for today" not in page("/").text
    house.now = at(17)
    assert "More at" not in page("/").text


def test_a_parent_sets_the_time(house, parent):
    job = {"title": "Dinner", "children": ["1"], "kind": "chore", "days": list("0123456"), "points": "5",
           "requires_approval": "on", "from_time": "17:00", "due_time": "19:30"}
    routine = {"title": "Bedtime", "children": ["1"], "days": list("0123456"), "from_time": "18:30", "active": "on",
               "step_order": "1", "step_id": "", "step_icon": "", "step_title": "Teeth", "step_points": "1"}
    assert "show before it is due" in parent.post("/admin/tasks/new", data=job | {"due_time": "17:00"}).text
    assert "before the quick bonus ends" in parent.post(
        "/admin/routines/new", data=routine | {"quick_bonus": "5", "quick_until": "18:00"}).text
    assert "from 5:00 pm" in parent.post("/admin/tasks/new", data=job, follow_redirects=True).text
    assert "from 6:30 pm" in parent.post("/admin/routines/new", data=routine, follow_redirects=True).text
    assert 'name="from_time" value="17:00"' in parent.get("/admin/tasks/1").text
    assert 'name="from_time" value="18:30"' in parent.get("/admin/routines/1").text
    parent.post("/admin/tasks/1", data=job | {"from_time": "", "active": "on"})
    assert "Dinner" in parent.get("/").text
