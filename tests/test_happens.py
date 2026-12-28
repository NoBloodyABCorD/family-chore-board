"""Jobs that never count as missed: tapped at most once a day, or each time it happens."""

import re
from datetime import date

import pytest
from conftest import DAY, at

from app.services import board_view, rules
from app.services.rules import RuleError

NEXT = date(2026, 12, 31)


@pytest.fixture
def parent(house):
    house.now = at(9)
    client = house.app.test_client()
    client.post("/admin/setup", data={"pin": "2468", "again": "2468"})
    return client


def food(house, **columns):
    return house.task(1, 1, title="Tried a new food", **{"happens": "each"} | columns)


def tile(house, now, child=0):
    return next(iter(board_view.kids(house.db, now)[child]["tiles"]), None)


def test_each_time_earns_its_own_star(house):
    job = food(house)
    assert (tile(house, at(8))["state"], tile(house, at(8))["note"]) == ("open", "each time")
    first = rules.tap_task(house.db, job, DAY, at(8))
    assert tile(house, at(8, 5))["state"] == "pending"
    with pytest.raises(RuleError):  # eager tapping counts once
        rules.tap_task(house.db, job, DAY, at(8, 9))
    assert (tile(house, at(8, 10))["state"], tile(house, at(8, 10))["note"]) == ("open", "1 today · 1 waiting for a grown-up")
    second = rules.tap_task(house.db, job, DAY, at(8, 10))  # also while the first still waits
    rules.approve(house.db, first, at(12))
    rules.approve(house.db, second, at(12))
    third = rules.tap_task(house.db, job, DAY, at(12))
    rules.reject(house.db, third, at(12, 1))
    assert (house.balance(1), tile(house, at(12, 1))["note"]) == (2, "2 today")
    assert tile(house, at(8, day=NEXT))["note"] == "each time"


def test_an_approved_tap_rests_before_the_next(house):
    job = food(house)
    rules.approve(house.db, rules.tap_task(house.db, job, DAY, at(8)), at(8, 1))
    resting = tile(house, at(8, 5))
    assert (resting["state"], resting["leaves"]) == ("done", None)  # it does not fade, because it comes back
    assert tile(house, at(8, 10))["state"] == "open"


def test_a_tap_can_be_taken_back_while_the_others_stay(house):
    job = food(house)
    rules.approve(house.db, rules.tap_task(house.db, job, DAY, at(8)), at(8, 1))
    wrong = rules.tap_task(house.db, job, DAY, at(10))
    assert tile(house, at(10, 1))["back"] == wrong
    rules.take_back_tap(house.db, wrong, at(10, 1))
    assert tile(house, at(10, 1))["note"] == "1 today"
    rules.tap_task(house.db, job, DAY, at(10, 2))
    assert house.scalar("SELECT COUNT(*) FROM completions WHERE status = 'pending'") == 1


def test_undoing_one_approval_leaves_the_others(house):
    job = food(house)
    taps = [rules.tap_task(house.db, job, DAY, at(hour)) for hour in (8, 10, 12)]
    for tap in taps:
        rules.approve(house.db, tap, at(13))
    rules.undo_approval(house.db, taps[1], at(14))
    assert (house.balance(1), tile(house, at(14))["note"]) == (2, "3 today · 1 waiting for a grown-up")
    rules.approve(house.db, house.scalar("SELECT id FROM completions WHERE status = 'pending'"), at(15))
    assert house.balance(1) == 3


@pytest.mark.parametrize("happens", ["once", "each"])
def test_nothing_is_missed(house, parent, happens):
    job = food(house, happens=happens, due_time="10:00")
    assert tile(house, at(9))["state"] == "open"
    house.now = at(11)
    page = parent.get("/").text
    assert "Tried a new food" not in page and "not done" not in page
    assert "Nothing was missed" in parent.get("/admin").text
    late = rules.tap_task(house.db, job, NEXT, at(9, day=NEXT))
    house.now = at(12, day=NEXT)
    assert "Not done: counts as missed" not in parent.get("/admin").text
    rules.reject(house.db, late, house.now)
    rules.sweep(house.db, at(12, day=date(2027, 1, 2)))
    assert (house.scalar("SELECT COUNT(*) FROM misses"), tile(house, house.now)) == (0, None)


def test_once_a_day_is_one_star(house):
    job = food(house, happens="once")
    rules.approve(house.db, rules.tap_task(house.db, job, DAY, at(7)), at(8))
    with pytest.raises(RuleError):
        rules.tap_task(house.db, job, DAY, at(12))
    assert house.balance(1) == 1
    rules.tap_task(house.db, job, NEXT, at(7, day=NEXT))


def test_after_its_time_the_days_taps_fade(house):
    job = food(house, due_time="10:00")
    tap = rules.tap_task(house.db, job, DAY, at(9))
    assert (tile(house, at(11))["state"], tile(house, at(11))["back"]) == ("pending", None)
    rules.approve(house.db, tap, at(12))
    assert (tile(house, at(12))["state"], tile(house, at(12))["leaves"]) == ("done", 0)


def test_the_child_is_done_while_it_stays_on_the_board(house, parent):
    food(house)
    rules.approve(house.db, rules.tap_task(house.db, house.task(1, title="Sweep"), DAY, at(8)), at(8))
    house.now = at(9)
    page = parent.get("/").text
    assert "All done for today" in page and "Tried a new food" in page


def test_a_parent_adds_one_and_changes_it(house, parent):
    form = {"title": "Kind deed", "children": ["1"], "kind": "chore", "days": list("0123456"), "points": "1",
            "requires_approval": "on", "happens": "each"}
    assert "cannot cost stars" in parent.post("/admin/tasks/new", data=form | {"miss_penalty": "2", "due_time": "18:00"}).text
    extra = {"extra_order": "1", "extra_id": "", "extra_icon": "", "extra_title": "More", "extra_points": "1"}
    assert "cannot have choices or extras" in parent.post("/admin/tasks/new", data=form | extra).text
    page = parent.post("/admin/tasks/new", data=form, follow_redirects=True).text
    assert "each time it happens" in page
    assert re.search(r'value="each" checked', parent.get("/admin/tasks/1").text)
    parent.post("/admin/tasks/1", data=form | {"happens": "once", "active": "on"})
    assert "never missed" in parent.get("/admin/tasks").text
