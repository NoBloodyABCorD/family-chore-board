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
    assert "Otis" in page and "Squire" in page and "/avatar/hero-knight-2-0/blue-" in page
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
    assert [tuple(r) for r in house.db.execute("SELECT perk_id, child_id FROM perk_uses")] == [(1, 1)]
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


# Perks that come back

PERKS = [("Movie", 2, None), ("Dinner", 3, None), ("Outing", 4, 20), ("Cake", 5, 0)]


@pytest.fixture
def perks(house):
    """Child 1 at level 5 on DAY. Returns a function that gives the states of the four perks after some days."""
    house.db.executemany("INSERT INTO perks (title, level, refill) VALUES (?, ?, ?)", PERKS)
    rules.adjust(house.db, 1, 140, "A good start", at(8))
    return lambda days: [p["state"] for p in hero.perks(house.db, 1, 5, later(days))]


def test_small_perks_share_one_pick_and_bad_days_only_pause_it(house, perks):
    assert perks(0) == ["ready"] * 4
    for perk in (1, 3, 4):
        hero.give_perk(house.db, perk, 1, later(0))
    assert perks(0) == ["resting", "ready", "resting", "given"]  # the day itself does not count
    for day in (1, 2, 3, 6, 7, 8):  # two days without stars between them
        good(house, day)
    assert hero.small_pick(house.db, 1, later(8)) == {"have": 6, "need": 7, "full": False}
    hero.give_perk(house.db, 2, 1, later(8))  # the one for reaching level 3 does not empty the pick
    good(house, 9)
    assert perks(9) == ["open", "open", "resting", "given"]
    assert perks(30)[:2] == ["open", "open"]
    hero.pick_perk(house.db, 1, 1, later(9))
    assert perks(9)[:2] == ["picked", "open"]
    hero.pick_perk(house.db, 2, 1, later(9))  # thought again
    assert perks(9)[:2] == ["open", "picked"]
    with pytest.raises(rules.RuleError):
        hero.give_perk(house.db, 1, 1, later(9))
    hero.give_perk(house.db, 2, 1, later(10))
    assert perks(10)[:2] == ["resting", "resting"]
    assert hero.small_pick(house.db, 1, later(10))["have"] == 0


def test_a_big_perk_fills_on_its_own_and_picks_do_not_pile_up(house, perks):
    hero.give_perk(house.db, 1, 1, later(0))
    hero.give_perk(house.db, 3, 1, later(0))
    for day in range(1, 41):
        good(house, day)
    assert (perks(19)[2], perks(20)[2]) == ("resting", "open")
    hero.pick_perk(house.db, 3, 1, later(40))
    hero.pick_perk(house.db, 1, 1, later(40))
    assert perks(40)[0] == perks(40)[2] == "picked"  # one does not take the other's place
    hero.give_perk(house.db, 3, 1, later(40))
    assert perks(41)[2] == "resting"
    assert [p["state"] for p in hero.perks(house.db, 2, 1, later(40))] == ["later"] * 4  # nobody else's


def test_good_days_use_the_number_of_that_day(house, perks):
    hero.give_perk(house.db, 1, 1, later(0))
    house.db.execute("INSERT INTO hero_targets VALUES (1, ?, 20)", (str(DAY + timedelta(days=2)),))
    good(house, 1)
    good(house, 2)
    good(house, 3)
    good(house, 3)
    assert hero.good_days(house.db, 1, DAY, DAY + timedelta(days=4)) == 2


def test_a_child_picks_and_a_parent_gives_or_says_not_now(house, perks):
    client = house.app.test_client()
    client.post("/admin/setup", data={"pin": "2468", "again": "2468", "keep": "1"})
    assert "reached level 2" in client.get("/admin").text
    client.post("/admin/perk/1/1/given")
    client.post("/hero/1/perk/1/pick")  # nothing has filled up yet
    assert house.scalar("SELECT COUNT(*) FROM perk_uses") == 1
    for day in range(8):
        good(house, day)
    house.now = later(7)
    page = client.get("/hero/1").text
    assert "Pick one!" in page and "/hero/1/perk/1/pick" in page
    assert "A grown-up knows!" in client.post("/hero/1/perk/1/pick", headers={"HX-Request": "true"}).text
    client.post("/hero/1/perk/1/pick")  # a double tap changes nothing
    assert "picked" in client.get("/admin").text
    client.post("/admin/perk/1/1/not-now")
    assert perks(7)[0] == "open"
    client.post("/hero/1/perk/1/pick")
    client.post("/hero/1/perk/1/back")
    client.post("/hero/1/perk/1/pick")
    page = client.post("/admin/perk/1/1/given", follow_redirects=True).text
    assert "Given to Otis: Movie" in page
    use = house.scalar("SELECT MAX(id) FROM perk_uses")
    assert perks(7)[0] == "resting" and f"/admin/perk/given/{use}/undo" in page
    client.post(f"/admin/perk/given/{use}/undo")
    client.post(f"/admin/perk/given/{use}/undo")
    assert perks(7)[0] == "picked"
    client.post("/admin/perk/1/1/given")
    client.post("/admin/perk/given/1/undo")  # the first one, long since used again
    assert perks(7)[0] == "resting"


def test_parents_set_the_good_days(house, perks):
    client = house.app.test_client()
    client.post("/admin/setup", data={"pin": "2468", "again": "2468", "keep": "1"})
    data = {"perk_order": ["1", "2"], "perk_id": ["1", "3"], "perk_icon": ["", ""], "perk_title": ["Movie", "Outing"],
            "perk_points": ["2", "4"], "perk_refill": ["", "45"], "pick_days": "5"}
    assert "at least 1 good day" in client.post("/admin/tasks/heroes", data=data | {"pick_days": "0"}).text
    assert "whole number" in client.post("/admin/tasks/heroes", data=data | {"perk_refill": ["", "x"]}).text
    client.post("/admin/tasks/heroes", data=data)
    assert [tuple(r) for r in house.db.execute("SELECT id, refill FROM perks WHERE active = 1")] == [(1, None), (3, 45)]
    assert hero.pick_days(house.db) == 5
    page = client.get("/admin/tasks/heroes").text
    assert 'name="pick_days" type="number" min="1" max="365" value="5"' in page and 'value="45"' in page and 'value="None"' not in page


def test_ranks_follow_the_theme():
    assert hero.RANKS.keys() == hero.THEMES.keys()
    assert {len(names) for names in hero.RANKS.values()} == {len(hero.RANK_LEVELS)}


def test_a_level_never_looks_like_a_price(house):
    client = house.app.test_client()
    rules.adjust(house.db, 1, 60, "A good start", at(9))  # level 3
    hero.pick_theme(house.db, 1, "fox")
    page = client.get("/hero/1").text
    assert "At level 4 you get: <b>Fox cub</b>" in page
    gear = page[page.index("My gear"):page.index("My badges")]
    assert "Snow fox" in gear and "M12 1.8l3.1" not in gear  # what is still locked has its name, and no star anywhere
    rules.adjust(house.db, 1, 4600, "A very good start", at(9))  # level 30, nothing left to come
    assert "you get: <b>" not in client.get("/hero/1").text
