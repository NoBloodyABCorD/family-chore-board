"""The hero page: levels, gear and badges."""

from datetime import date

import pytest

from app.services import hero, rules
from tests.conftest import at


def level(house, child=1):
    return hero.level_at(hero.stars_earned(house.db, child))


@pytest.mark.parametrize("stars, expected", [(0, 1), (19, 1), (20, 2), (49, 2), (50, 3), (539, 9), (540, 10)])
def test_levels_take_a_little_more_each_time(stars, expected):
    assert hero.level_at(stars) == expected


def test_spending_misses_and_deductions_never_lower_a_level(house):
    house.earn(1, 30, at(9))
    rules.adjust(house.db, 1, 20, "Kind words", at(9))
    assert level(house) == 3
    rules.request_reward(house.db, 1, 1, at(10))
    rules.decide_reward(house.db, 1, True, at(10))
    rules.adjust(house.db, 1, -10, "Unkind words", at(10))
    house.task(1, due_time="11:00", miss_penalty=5)
    rules.sweep(house.db, at(12))
    assert house.balance(1) == 20
    assert level(house) == 3


def test_an_undone_award_no_longer_counts(house):
    rules.adjust(house.db, 1, 60, "Typed wrong", at(9))
    assert level(house) == 3
    rules.undo_adjustment(house.db, house.scalar("SELECT MAX(id) FROM ledger"), at(9))
    assert level(house) == 1
    assert hero.counts(house.db, 1)["cheers"] == 0


def test_badges_count_what_was_done(house):
    _, steps = house.bedtime()
    for step in steps:
        rules.tap_step(house.db, step, 1, at(19).date(), at(19))
    house.earn(1, 10, at(19))
    rules.tap_task(house.db, house.task(1), at(19).date(), at(19))  # still waiting for a parent
    counts = hero.counts(house.db, 1)
    assert counts == {"steps": 4, "on_time": 1, "jobs": 1, "cheers": 0, "days": 1, "goals": 0}
    assert hero.counts(house.db, 2) == dict.fromkeys(counts, 0)


def test_a_reached_goal_counts_for_everyone_who_helped(house):
    house.earn(1, 499, at(9))
    house.earn(2, 1, at(9))
    assert [hero.counts(house.db, child)["goals"] for child in (1, 2, 3)] == [1, 1, 0]


def test_badge_metals():
    assert hero.badge(*hero.BADGES["jobs"], 9)["metal"] is None
    silver = hero.badge(*hero.BADGES["jobs"], 50)
    assert (silver["metal"], silver["next"], silver["target"], silver["percent"]) == ("silver", "gold", 200, 25)
    done = hero.badge(*hero.BADGES["jobs"], 700)
    assert (done["metal"], done["next"], done["percent"]) == ("rainbow", None, 100)


def test_the_name_opens_the_hero_page(house):
    client = house.app.test_client()
    house.earn(1, 60, at(9))
    assert 'href="/hero/1"' in client.get("/").text
    page = client.get("/hero/1", headers={"HX-Request": "true"}).text
    assert "Otis" in page and "Star Scout" in page and "/avatar/hero-2/blue-" in page
    house.db.execute("UPDATE children SET active = 0 WHERE id = 1")
    assert client.get("/hero/1").status_code == 404


def test_the_picture_shows_the_gear_in_its_address(house):
    client = house.app.test_client()
    spec = "blue-light-short-brown-smile-no-none-tee-none-medium"
    pictures = [client.get(f"/avatar/hero-{worn}/{spec}.svg") for worn in range(len(hero.GEAR) + 1)]
    assert all(p.status_code == 200 for p in pictures)
    assert len({p.data for p in pictures}) == len(pictures)
    assert client.get(f"/avatar/hero-{len(hero.GEAR) + 1}/{spec}.svg").status_code == 404
    assert client.get("/avatar/hero-1/nonsense.svg").status_code == 404


def test_the_week_starts_again_on_saturday(house):
    house.earn(1, 8, at(9))
    rules.adjust(house.db, 1, 5, "Kind words", at(9))
    child = house.db.execute("SELECT * FROM children WHERE id = 1").fetchone()
    with house.app.test_request_context():
        page = hero.page(house.db, child, at(9))
        assert [d["stars"] for d in page["week"]["days"]] == [0, 0, 0, 0, 8, 0, 0]  # Saturday first, today is Wednesday
        assert (page["week"]["stars"], page["week"]["jobs"], page["last_week"]["stars"]) == (8, 1, 0)
        page = hero.page(house.db, child, at(9, day=date(2027, 1, 2)))
        assert (page["week"]["stars"], page["last_week"]["stars"]) == (0, 8)
