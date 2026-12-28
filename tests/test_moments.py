"""Small celebrations: each plays once on a screen, and a refresh never starts it again."""

import json
import re

import pytest
from conftest import DAY, at

from app.services import avatar, rules

HTMX = {"HX-Request": "true"}
ON = {"on": DAY.isoformat()}


@pytest.fixture
def screen(house):
    house.now = at(17)
    return Screen(house.app.test_client())


class Screen:
    """A tablet that keeps the board open."""

    def __init__(self, client):
        self.client = client
        self.show(client.get("/"))

    def show(self, response):
        page = response.get_data(as_text=True)
        if address := re.search(r'hx-get="(/board/live[^"]+)"', page):
            self.address = address.group(1).replace("&amp;", "&")
        return page

    def refresh(self):
        return self.show(self.client.get(self.address, headers=HTMX))

    def tap(self, url, **data):
        return self.show(self.client.post(url, data=ON | data, headers=HTMX))

    def open(self, url):
        return self.show(self.client.get(url, headers=HTMX))


def still(page):
    return not re.search(r'move-|class="(burst|confetti|gain)"|\bpaid\b|\bgrew\b|\bjust\b', page)


def test_a_tapped_job_moves_once(house, screen):
    job = house.task(1)
    house.task(2)
    page = screen.tap(f"/tap/task/{job}")
    assert page.count("move-tap") == page.count('class="burst"') == 1 and "gain" not in page
    assert still(screen.refresh()) and screen.refresh() == ""
    assert still(screen.tap(f"/tap/task/{job}"))  # a second tap changes nothing


def test_a_yes_from_a_parent_moves_once_on_each_screen(house, screen):
    tap = rules.tap_task(house.db, house.task(1, 10), DAY, at(17))
    other = Screen(screen.client)
    assert still(screen.refresh())
    rules.approve(house.db, tap, at(17))
    for board in (screen, other):
        page = board.refresh()
        assert page.count("move-paid") == page.count('class="gain"') == 1 and '+<span class="stars">10<' in page and "--from:" in page
        assert "confetti" not in page  # the goal is still far away
        assert still(board.refresh())
    assert still(screen.show(screen.client.get("/")))  # loaded anew, it has seen nothing yet


def test_only_stars_that_stayed_are_news(house, screen):
    rules.undo_approval(house.db, _approved(house), at(17))
    page = screen.refresh()
    assert "gain" not in page and "grew" not in page


def _approved(house):
    tap = rules.tap_task(house.db, house.task(1, 10), DAY, at(17))
    rules.approve(house.db, tap, at(17))
    return tap


def test_a_reached_goal_gets_confetti_once(house, screen):
    house.earn(1, 495, at(17))
    assert "confetti" not in screen.refresh()
    house.earn(2, 10, at(17))
    assert 'class="confetti"' in screen.refresh()
    house.earn(2, 10, at(17))
    assert "confetti" not in screen.refresh()


def test_the_last_step_gets_confetti(house, screen):
    routine, steps = house.bedtime()
    pages = [screen.tap(f"/tap/step/{step}/2") for step in steps]
    assert ["confetti" in p for p in pages] == [False, False, False, True]
    assert all(p.count("done just") == p.count('class="burst"') == 1 for p in pages)
    assert still(screen.open(f"/routine/{routine}/2"))


def test_quests_choices_and_extras_move(house, screen):
    quest = house.task(None, 5, kind="quest", days=())
    assert "move-claim" in screen.tap(f"/quest/{quest}/take", child_id=2)
    claim = house.scalar("SELECT MAX(id) FROM quest_claims")
    assert "move-tap" in screen.tap(f"/claim/{claim}/done")
    dinner, ate_all, _ = house.meal()
    assert "move-tap" in screen.tap(f"/tap/task/{dinner}", option=ate_all)
    table = house.task(1)
    dishes, _ = house.extras(table)
    assert "done just" in screen.tap(f"/tap/task/{table}")
    assert "done just" in screen.tap(f"/tap/extra/{table}/{dishes}/add")
    assert still(screen.tap(f"/tap/extra/{table}/{dishes}/remove"))


def test_sheets_move_when_they_open_and_not_after_a_tap_inside(house, screen):
    assert 'class="opening"' in screen.open("/hero/1")
    assert 'class="opening"' not in screen.tap("/hero/1/theme", theme="pirate")
    assert 'class="opening"' in screen.open("/prizes/1")
    assert 'class="opening"' not in screen.open("/prizes/1?back")
    house.earn(1, 20, at(17))
    reward = house.scalar("SELECT MIN(id) FROM rewards")
    asked = screen.tap(f"/reward/{reward}/request", child_id=1)
    assert "asked just" in asked and 'class="opening"' not in asked


def test_a_new_level_is_news_until_midnight(house, screen):
    assert "New level!" not in screen.open("/hero/1")
    house.earn(1, 20, at(17))
    page = screen.open("/hero/1")
    assert "New level!" in page and 'class="confetti"' in page
    page = screen.tap("/hero/1/theme", theme="pirate")
    assert "New level!" in page and "confetti" not in page
    house.now = at(8, day=DAY.replace(day=31))
    assert "New level!" not in screen.open("/hero/1")


def test_the_figure_of_the_child_hops(house, screen):
    house.db.execute("UPDATE children SET avatar = ? WHERE id = 2", (json.dumps(avatar.clean({})),))
    page = screen.tap(f"/tap/task/{house.task(2)}")
    assert 'class="up"' in page and re.search(r'<img class="\w+ hops"', page)
    house.earn(2, 5, at(17))
    assert re.search(r'<img class="\w+ cheers"', screen.refresh())
