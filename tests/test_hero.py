"""The hero page: levels, gear and badges."""

from datetime import date, timedelta

import pytest

from app.services import hero, rules
from tests.conftest import DAY, at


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
    assert "Otis" in page and "Star Scout" in page and "/avatar/hero-knight-2-0/blue-" in page
    house.db.execute("UPDATE children SET active = 0 WHERE id = 1")
    assert client.get("/hero/1").status_code == 404


def test_the_picture_shows_the_gear_in_its_address(house):
    client = house.app.test_client()
    spec = "blue-light-short-brown-smile-no-none-tee-none-medium"
    shown = [(theme, worn, world) for theme in hero.THEMES for worn in range(len(hero.GEAR) + 1) for world in range(len(hero.WORLD) + 1)]
    pictures = [client.get("/avatar/hero-%s-%d-%d/%s.svg" % (*which, spec)) for which in shown]
    assert all(p.status_code == 200 for p in pictures)
    assert len({p.data for p in pictures}) == len(pictures)
    for wrong in ("knight-7-0", "knight-0-5", "wizard-1-1"):
        assert client.get(f"/avatar/hero-{wrong}/{spec}.svg").status_code == 404
    assert client.get("/avatar/hero-knight-1-1/nonsense.svg").status_code == 404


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


# Hearts: DAY is the first day heroes exist in this home

def later(days, hour=9):
    return at(hour, day=DAY + timedelta(days=days))


def left(house, days, child=1):
    return hero.hearts(house.db, child, DAY + timedelta(days=days))["left"]


def good(house, days, child=1):
    rules.adjust(house.db, child, 10, "Kind words", later(days))


def test_empty_days_take_a_heart_and_a_good_day_gives_two(house):
    house.task(1)
    good(house, 0)
    assert [left(house, days) for days in range(10)] == [7, 7, 6, 5, 4, 3, 2, 1, 0, 0]
    good(house, 9)
    assert left(house, 9) == 2  # at once
    good(house, 10)
    assert left(house, 10) == 4


def test_a_day_counts_what_a_parent_took_away_but_not_spending(house):
    house.task(1)
    good(house, 0)
    for day, change in ((1, -1), (2, 0)):
        good(house, day)
        if change:
            rules.adjust(house.db, 1, change, "Unkind words", later(day))
    assert left(house, 2) == 7 and left(house, 1) == 7  # the first was already full
    assert hero.hearts(house.db, 1, DAY + timedelta(days=1))["today"] == 9
    rules.request_reward(house.db, 1, 1, later(2))
    rules.decide_reward(house.db, 1, True, later(2))
    assert hero.hearts(house.db, 1, DAY + timedelta(days=2))["today"] == 10


def test_days_off_sick_days_and_days_without_jobs_take_nothing(house):
    house.task(1, days=(0, 1, 2, 3, 4))  # Monday to Friday
    good(house, 0)  # a Wednesday
    assert left(house, 5) == 5  # Thursday and Friday, not the weekend
    rules.add_skip_day(house.db, DAY + timedelta(days=1), "holiday", later(1))
    assert left(house, 5) == 6
    house.db.execute("INSERT INTO hero_rests (child_id, first_on, last_on) VALUES (1, ?, ?)", (str(DAY + timedelta(days=2)),) * 2)
    assert left(house, 5) == 7


def test_a_new_number_for_a_good_day_leaves_the_past_alone(house):
    house.task(1)
    good(house, 0)
    good(house, 1)
    house.db.execute("INSERT INTO hero_targets VALUES (1, ?, 20)", (str(DAY + timedelta(days=2)),))
    good(house, 2)
    assert (left(house, 2), left(house, 3)) == (7, 6)
    house.db.execute("INSERT INTO hero_targets VALUES (1, ?, 0)", (str(DAY + timedelta(days=3)),))
    assert left(house, 30) == 7


def test_the_newest_gear_wears_out_first_and_levels_and_pets_stay(house):
    assert [[hero.fresh(owned, n) for n in range(5)] for owned in (1, 3, 6)] == [[0, 1, 1, 1, 1], [0, 1, 2, 3, 3], [0, 2, 4, 6, 6]]
    house.task(1)
    rules.adjust(house.db, 1, 600, "A very good start", at(9))  # level 10
    child = house.db.execute("SELECT * FROM children WHERE id = 1").fetchone()
    with house.app.test_request_context():
        page = hero.page(house.db, child, later(5))
        assert [g["state"] for g in page["gear"]] == ["got", "got", "tired", "tired", "next", "later"]
        page = hero.page(house.db, child, later(8))
        assert [g["state"] for g in page["gear"]] == ["worn-out"] * 4 + ["next", "later"]
        assert (page["level"], [w["state"] for w in page["world"]]) == (10, ["got", "next", "later", "later"])
        assert "/hero-knight-0-1/" in page["picture"]


def test_a_child_picks_a_theme(house, monkeypatch):
    client = house.app.test_client()
    page = client.post("/hero/1/theme", data={"theme": "neon"}, headers={"HX-Request": "true"}).text
    assert "/avatar/hero-neon-0-0/" in page
    monkeypatch.setitem(hero.THEMES, "knight", hero.THEMES["knight"] | {"level": 5})
    for closed in ("knight", "super", "wizard"):
        client.post("/hero/1/theme", data={"theme": closed})
    assert house.scalar("SELECT hero_theme FROM children WHERE id = 1") == "neon"
    assert "Knight, at level 5" in client.get("/hero/1").text


def test_parents_set_perks_and_give_them_once(house):
    client = house.app.test_client()
    client.post("/admin/setup", data={"pin": "2468", "again": "2468"})
    data = {"perk_order": ["1", "2"], "perk_id": ["", ""], "perk_icon": ["🍽️", ""], "perk_title": ["Pick dinner", "Stay up late"],
            "perk_points": ["3", "5"]}
    assert "level 2 or higher" in client.post("/admin/tasks/heroes", data=data | {"perk_points": ["1", "5"]}).text
    client.post("/admin/tasks/heroes", data=data)
    assert "reached level" not in client.get("/admin").text
    rules.adjust(house.db, 1, 60, "Kind words", at(0))
    assert "reached level 3" in client.get("/admin").text and "ask a grown-up!" in client.get("/hero/1").text
    client.post("/admin/perk/2/1/given")  # level 5 is not reached
    client.post("/admin/perk/1/1/given")
    client.post("/admin/perk/1/1/given")
    assert [tuple(r) for r in house.db.execute("SELECT perk_id, child_id FROM perks_given")] == [(1, 1)]
    client.post("/admin/tasks/heroes", data={k: v[1:] for k, v in data.items()} | {"perk_id": ["2"]})
    assert "had it" in client.get("/hero/1").text  # removed, but the child had it
    assert "Pick dinner" not in client.get("/hero/2").text


def test_parents_set_good_days_and_rest_days(house):
    client = house.app.test_client()
    client.post("/admin/setup", data={"pin": "2468", "again": "2468"})
    client.post("/admin/tasks/heroes/good-day", data={"stars_1": "12", "stars_2": "10", "stars_3": "5"})
    assert [hero.target(house.db, child, DAY) for child in (1, 2, 3)] == [12, 10, 5]
    client.post("/admin/tasks/heroes/good-day", data={"stars_1": "x", "stars_2": "1", "stars_3": "1"})
    assert hero.target(house.db, 1, DAY) == 12
    client.post("/admin/tasks/heroes/rest", data={"children": ["2", "3"], "first_on": "2026-12-30", "last_on": "2027-01-01"})
    client.post("/admin/tasks/heroes/rest", data={"children": ["2"], "first_on": "2026-12-30", "last_on": "2026-12-01"})
    assert client.get("/admin/tasks/heroes").text.count("today to Fri Jan 1") == 2
    client.post("/admin/tasks/heroes/rest/1/remove")
    assert house.scalar("SELECT COUNT(*) FROM hero_rests") == 1


def test_the_fox_theme_brings_ears_and_the_cub_early(house):
    for theme in hero.THEMES:  # every theme has every piece, and as much gear at each level as the others
        gear, world = hero.pieces_of(theme)
        assert [at for at, _ in gear] == [at for at, _ in hero.GEAR]
        assert {key for _, key in gear + world} == {key for _, key in hero.GEAR + hero.WORLD} == set(hero.THEMES[theme]["pieces"])
    rules.adjust(house.db, 1, 90, "A good start", at(9))  # level 4
    hero.pick_theme(house.db, 1, "fox")
    child = house.db.execute("SELECT * FROM children WHERE id = 1").fetchone()
    with house.app.test_request_context():
        page = hero.page(house.db, child, at(9))
        assert [(p["name"], p["state"]) for p in page["gear"][:3]] == [("Fox tail", "got"), ("Fox ears", "got"), ("Paw boots", "next")]
        assert [(p["name"], p["state"]) for p in page["world"][:2]] == [("Fox cub", "got"), ("Fox den", "next")]
        page = hero.page(house.db, dict(child, hero_theme="forest"), at(9))
        assert [(p["name"], p["level"], p["state"]) for p in page["world"][:1]] == [("Fox", 10, "next")]
