"""Quests: taking, finishing, putting back, and the parent pages."""

import re
from datetime import date

import pytest
from conftest import at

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
