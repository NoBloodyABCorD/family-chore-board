"""Quests: taking, finishing, putting back, and the parent pages."""

import re
from datetime import date

import pytest
from conftest import DAY, at

from app.services import hero, quests, rules
from app.services.rules import RuleError

HTMX = {"HX-Request": "true"}


@pytest.fixture
def client(house):
    house.now = at(17)
    return house.app.test_client()


def add(house, **columns):
    row = {"kind": "quest", "title": "Read aloud", "points": 8, "category": "reader", "active_from": rules.to_utc(at(0))} | columns
    return house.db.execute(f"INSERT INTO tasks ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values())).lastrowid


def claim(house):
    return house.scalar("SELECT MAX(id) FROM quest_claims")


def test_from_the_board_to_the_stars_and_the_badge(house, client):
    quest = add(house)
    assert "who takes it?" in client.get("/").text
    assert 'value="2"' in client.get(f"/quest/{quest}/who", headers=HTMX).text
    page = client.post(f"/quest/{quest}/take", data={"child_id": 2}, headers=HTMX).text
    assert "Wren took it" in page and f'href="/claim/{claim(house)}"' in page
    assert client.get(f"/quest/{quest}/who").status_code == 404
    assert "I did it!" in client.get(f"/claim/{claim(house)}", headers=HTMX).text
    assert "Waiting for a grown-up" in client.post(f"/claim/{claim(house)}/done", headers=HTMX).text
    client.post("/admin/setup", data={"pin": "2468", "again": "2468"})
    assert "Read aloud" in client.get("/admin").text
    client.post(f"/admin/approve/{house.scalar('SELECT MAX(id) FROM completions')}")
    assert house.balance(2) == 8
    assert house.scalar("SELECT kind FROM ledger") == "quest"
    assert house.goal(at(17)) == 8
    page = client.get("/").text
    assert 'id="quests"' not in page and "done at 5:00 pm" in page
    assert [(b["name"], b["count"], b["target"]) for b in hero.badges(house.db, 2)][-1] == ("Reader", 1, 5)


def test_the_first_tap_wins(house):
    quest = add(house)
    quests.take(house.db, quest, 1, at(9))
    for child in (1, 2):
        with pytest.raises(RuleError):
            quests.take(house.db, quest, child, at(9))


def test_every_child_can_do_it_once(house):
    quest = add(house, max_takers=1000)
    for child in (1, 2, 3):
        assert quests.open_quest(house.db, quest, at(9))
        quests.take(house.db, quest, child, at(9))
    assert quests.open_quest(house.db, quest, at(9)) is None
    with pytest.raises(RuleError):
        quests.take(house.db, quest, 1, at(9))


def test_a_quest_can_be_put_back_until_it_is_done(house):
    quest = add(house)
    quests.take(house.db, quest, 1, at(9))
    quests.put_back(house.db, claim(house), at(9))
    quests.take(house.db, quest, 2, at(9))
    quests.finish(house.db, claim(house), at(10))
    for action in (quests.put_back, quests.finish):
        with pytest.raises(RuleError):
            action(house.db, claim(house), at(10))


def test_a_rejected_quest_stays_with_the_child_and_costs_nothing(house):
    quest = add(house)
    quests.take(house.db, quest, 1, at(9))
    rules.reject(house.db, quests.finish(house.db, claim(house), at(10)), at(11))
    assert [q["status"] for q in quests.claims(house.db, 1, at(11))] == [None]
    rules.approve(house.db, quests.finish(house.db, claim(house), at(12)), at(12))
    assert house.balance(1) == 8


def test_an_expired_quest_leaves_the_board_without_a_miss(house):
    quest = add(house, expires_at=rules.to_utc(at(0, day=date(2026, 12, 31))))
    quests.take(house.db, quest, 1, at(9))
    later = at(9, day=date(2026, 12, 31))
    rules.sweep(house.db, later)
    assert quests.on_board(house.db, later) == [] and quests.claims(house.db, 1, later) == []
    assert house.scalar("SELECT COUNT(*) FROM misses") == 0
    with pytest.raises(RuleError):
        quests.finish(house.db, claim(house), later)


def test_a_tap_before_the_last_day_ends_can_be_approved_later(house):
    quest = add(house, expires_at=rules.to_utc(at(0, day=date(2026, 12, 31))))
    quests.take(house.db, quest, 1, at(9))
    tapped = quests.finish(house.db, claim(house), at(23))
    later = at(9, day=date(2026, 12, 31))
    assert [q["status"] for q in quests.claims(house.db, 1, later)] == ["pending"]
    rules.approve(house.db, tapped, later)
    assert house.balance(1) == 8


def test_parents_add_edit_and_offer_again(house, client):
    assert client.get("/admin/tasks/quests").status_code == 302
    client.post("/admin/setup", data={"pin": "2468", "again": "2468"})
    form = {"title": "Rake leaves", "icon": "🍂", "points": "12", "takers": "first", "category": "nature",
            "last_day": "2027-01-02", "requires_approval": "on"}
    client.post("/admin/tasks/quests/new", data=form)
    quest = house.scalar("SELECT id FROM tasks WHERE title = 'Rake leaves'")
    page = client.get("/admin/tasks/quests").text
    assert "nobody took it yet" in page and "badge: Nature" in page and "last day Sat Jan 2" in page
    assert "until Saturday" in client.get("/").text
    page = client.get(f"/admin/tasks/quests/{quest}").text
    assert 'value="2027-01-02"' in page and re.search(r'value="nature" checked', page)
    client.post(f"/admin/tasks/quests/{quest}", data=form | {"points": "15"})  # not switched on
    assert "Rake leaves" not in client.get("/").text
    copy = client.get(f"/admin/tasks/quests/new?copy={quest}").text
    assert 'value="Rake leaves"' in copy and 'value="15"' in copy and "2027-01-02" not in copy
    assert "is empty" in client.post("/admin/tasks/quests/new", data=form | {"title": " "}).text


def test_badges_are_renamed_added_and_removed(house, client):
    client.post("/admin/setup", data={"pin": "2468", "again": "2468"})
    data = {"badge_order": ["1", "2"], "badge_id": ["1", ""], "badge_icon": ["🏅", "🚲"],
            "badge_title": ["Big helper", "Cyclist"], "badge_points": ["3", "4"]}
    assert "at least 1 quest" in client.post("/admin/tasks/badges", data=data | {"badge_points": ["0", "4"]}).text
    client.post("/admin/tasks/badges", data=data)
    house.restart()
    assert [tuple(r) for r in house.db.execute("SELECT name, threshold FROM badges")] == [("Big helper", 3), ("Cyclist", 4)]
    assert house.scalar("SELECT category FROM badges WHERE id = 1") == "helper"


def test_a_waiting_quest_can_be_taken_back_and_its_approval_undone(house, client):
    quests.take(house.db, add(house, expires_at=rules.to_utc(at(20))), 1, at(9))
    tap = quests.finish(house.db, claim(house), at(17))
    with pytest.raises(RuleError, match="double"):
        rules.take_back_tap(house.db, tap, at(17, second=1))
    house.now = at(17, 1)
    assert f'hx-post="/tap/{tap}/back"' in client.get("/").text
    assert f'href="/claim/{claim(house)}"' in client.post(f"/tap/{tap}/back", headers=HTMX).text
    tap = quests.finish(house.db, claim(house), at(17, 2))
    assert rules.approve(house.db, tap, at(17, 3))["title"] == "Read aloud"
    assert rules.undo_approval(house.db, tap, at(17, 4)) == (8, 8)
    assert (house.balance(1), house.goal(at(17, 4)), hero.stars_earned(house.db, 1)) == (0, 0, 0)
    assert not hero.badges(house.db, 1)[-1]["count"]
    rules.approve(house.db, tap + 1, at(17, 5))
    assert house.balance(1) == 8
    rules.undo_approval(house.db, tap + 1, at(17, 6))
    with pytest.raises(RuleError, match="over"):  # the quest has ended: a parent decides
        rules.take_back_tap(house.db, tap + 2, at(20, 5))
    house.now = at(20, 5)
    assert "/back" not in client.get("/").text


# Quests that come back on chosen days ----------------------------------------------------

NEXT = date(2026, 12, 31)


def daily(house, days=range(7), **columns):
    quest = add(house, title="Feed the cats", points=4, **columns)
    house.db.executemany("INSERT INTO task_days VALUES (?, ?)", [(quest, d) for d in days])
    return quest


def test_a_daily_quest_is_fresh_every_day_and_the_first_tap_wins(house):
    quest = daily(house)
    for day in (DAY, NEXT):
        quests.take(house.db, quest, 1, at(9, day=day))
        for child in (1, 2):
            with pytest.raises(RuleError):
                quests.take(house.db, quest, child, at(9, day=day))
        rules.approve(house.db, quests.finish(house.db, claim(house), at(10, day=day)), at(11, day=day))
        assert quests.on_board(house.db, at(12, day=day)) == []
    assert (house.balance(1), house.scalar("SELECT group_concat(on_date) FROM ledger")) == (8, "2026-12-30,2026-12-31")


def test_a_daily_quest_ends_at_its_time_and_costs_nothing(house, client):
    quest = daily(house, due_time="19:30")
    page = client.get("/").text
    assert "Feed the cats" in page and "until 7:30 pm" in page
    quests.take(house.db, quest, 1, at(19))
    assert quests.claims(house.db, 1, at(19, 30)) and not quests.claims(house.db, 1, at(19, 31))  # one GRACE later
    assert quests.on_board(house.db, at(19, 31)) == []
    with pytest.raises(RuleError):
        quests.finish(house.db, claim(house), at(19, 31))
    with pytest.raises(RuleError):
        quests.take(house.db, quest, 2, at(19, 31))
    rules.sweep(house.db, at(9, day=NEXT))
    assert house.scalar("SELECT COUNT(*) FROM misses") + house.scalar("SELECT COUNT(*) FROM ledger") == 0
    assert quests.open_quest(house.db, quest, at(9, day=NEXT)) and not quests.claims(house.db, 1, at(9, day=NEXT))
    with pytest.raises(RuleError):  # yesterday's claim is not today's
        quests.finish(house.db, claim(house), at(9, day=NEXT))


def test_a_quest_on_chosen_days_only(house):
    quest = daily(house, days=[3])  # Thursdays
    assert not quests.open_quest(house.db, quest, at(9)) and quests.open_quest(house.db, quest, at(9, day=NEXT))
    with pytest.raises(RuleError):
        quests.take(house.db, quest, 1, at(9))


def test_a_daily_tap_at_the_last_second_counts_for_its_day(house):
    quests.take(house.db, daily(house), 1, at(23, 59))
    quests.finish(house.db, claim(house), at(0, 0, NEXT, 30))
    assert house.scalar("SELECT on_date FROM completions") == "2026-12-30"


def test_a_waiting_daily_quest_does_not_block_the_next_day(house, client):
    quest = daily(house, due_time="19:30")
    quests.take(house.db, quest, 1, at(9))
    tap = quests.finish(house.db, claim(house), at(10))
    house.now = at(9, day=NEXT)
    assert "/back" not in client.get("/").text  # yesterday's is over, so a parent decides
    with pytest.raises(RuleError, match="over"):
        rules.take_back_tap(house.db, tap, house.now)
    quests.take(house.db, quest, 1, house.now)
    rules.approve(house.db, tap, house.now)
    rules.undo_approval(house.db, tap, house.now)
    assert [q["status"] for q in quests.claims(house.db, 1, house.now)] == ["pending", None]
    rules.reject(house.db, tap + 1, house.now)
    assert [(q["status"], q["day"]) for q in quests.claims(house.db, 1, house.now)] == [(None, "2026-12-31")]
    assert house.balance(1) == 0


def test_every_child_can_do_a_daily_quest_each_day(house):
    quest = daily(house, max_takers=1000)
    for day in (DAY, NEXT):
        for child in (1, 2, 3):
            quests.take(house.db, quest, child, at(9, day=day))
        assert quests.open_quest(house.db, quest, at(9, day=day)) is None


def test_parents_set_the_days_and_see_who_did_it(house, client):
    client.post("/admin/setup", data={"pin": "2468", "again": "2468"})
    form = {"title": "Feed the cats", "points": "4", "takers": "first", "repeats": "days", "days": ["0", "2", "4"], "from_time": "16:00", "due_time": "19:30"}
    assert "start before" in client.post("/admin/tasks/quests/new", data=form | {"from_time": "20:00"}).text
    assert "at least one day" in client.post("/admin/tasks/quests/new", data=form | {"days": []}).text
    client.post("/admin/tasks/quests/new", data=form)
    quest = house.scalar("SELECT id FROM tasks WHERE title = 'Feed the cats'")
    quests.take(house.db, quest, 2, house.now)
    page = client.get("/admin/tasks/quests").text
    assert "Mon, Wed, Fri from 4:00 pm until 7:30 pm · today: Wren took it" in page and "Offer again" not in page
    quests.finish(house.db, claim(house), house.now)  # no approval needed: paid at once
    assert "last 7 days: Wren 1" in client.get("/admin/tasks/quests").text
    page = client.get(f"/admin/tasks/quests/{quest}").text
    assert re.search(r'value="days" checked', page) and 'value="19:30"' in page and page.count('name="days"') == 7
    client.post(f"/admin/tasks/quests/{quest}", data=form | {"repeats": "", "active": "on"})
    assert house.scalar("SELECT COUNT(*) FROM task_days") == 0
    assert quests.open_quest(house.db, quest, house.now)  # now offered once


def test_a_daily_quest_shows_from_its_time_on(house):
    quest = daily(house, from_time="16:00")
    with pytest.raises(RuleError):
        quests.take(house.db, quest, 1, at(15, 59))
    assert not quests.on_board(house.db, at(15, 59)) and quests.on_board(house.db, at(16))
    assert quests.on_board(house.db, at(0, 0, NEXT, 30)) and not quests.on_board(house.db, at(0, 1, NEXT))
