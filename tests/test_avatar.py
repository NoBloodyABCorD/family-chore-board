"""The children's figures: the drawing, the parent page, and where they show."""

import json
import re
from pathlib import Path
from xml.etree import ElementTree

import pytest
from conftest import SETUP, at

from app.routes import admin
from app.services import avatar, theme

CSS = Path(__file__).resolve().parent.parent / "app/static/css"
WREN = {"color": "red", "skin": "tan", "hair": "bun", "haircolor": "black", "mouth": "grin", "freckles": "yes",
        "glasses": "round", "clothes": "dress", "extra": "bow", "size": "small"}


@pytest.fixture
def parent(house):
    house.now = at(17)
    admin._tries.clear()
    client = house.app.test_client()
    client.post("/admin/setup", data={"pin": "2468", "again": "2468"})
    return client


def text(response):
    return response.get_data(as_text=True)


def test_every_choice_draws_something_of_its_own(parent):
    start = avatar.clean({})
    for view in ("face", "everyday", "warm", "rain"):
        looks = [("blue", start)] + [(c, start) for c in avatar.COLORS[1:]]
        looks += [("blue", start | {part: value}) for part, names in avatar.PARTS.items() if part != "size"
                  for value in list(names)[1:]]
        drawings = []
        for color, parts in looks:
            response = parent.get(f"/avatar/{view}/{'-'.join([color, *parts.values()])}.svg?v=1")
            assert response.mimetype == "image/svg+xml" and "max-age=31536000" in response.headers["Cache-Control"]
            ElementTree.fromstring(response.data)
            drawings.append(response.data)
        if view in ("face", "everyday"):
            assert len(set(drawings)) == len(looks)


@pytest.mark.parametrize("spec", ["blue", "mauve-light-short-brown-smile-no-none-tee-none-medium",
                                  "blue-light-short-brown-smile-no-none-tee-none-huge"])
def test_an_unknown_drawing_is_not_found(parent, spec):
    response = parent.get(f"/avatar/face/{spec}.svg?v=1")
    assert response.status_code == 404 and "max-age" not in response.headers["Cache-Control"]


def test_a_figure_is_tried_out_then_saved_and_shown(house, parent):
    board = re.search(r'hx-get="(/board/live[^"]+)"', text(parent.get("/"))).group(1).replace("&amp;", "&")
    assert "/avatar/" not in text(parent.get("/"))
    preview = text(parent.get("/admin/children/2", query_string=WREN, headers={"HX-Request": "true"}))
    assert "<html" not in preview and "/avatar/face/red-tan-bun-black-grin-yes-round-dress-bow-small.svg" in preview
    assert house.scalar("SELECT avatar FROM children WHERE id = 2") is None

    parent.post("/admin/children/2", data=WREN)
    page = text(parent.get(board, headers={"HX-Request": "true"}))
    assert 'class="kid red"' in page
    assert "/avatar/face/red-tan-bun" in page and "/avatar/warm/red-tan-bun" in page  # it is winter
    assert page.count("/avatar/") == 3  # over the title, by the name and in the landscape; the others have no figure yet
    assert re.search(r'class="peek".*--skin:#c08552.*/avatar/face/red-tan-bun', page)  # hands in the colour of the face
    house.task(2)
    assert "/avatar/face/red-tan-bun" in text(parent.get("/admin/tasks"))


def test_the_picked_color_outlives_the_setup_file_but_it_colors_the_rest(house, parent):
    parent.post("/admin/children/2", data=WREN)
    (house.folder / "setup.toml").write_text(SETUP.replace('"pink"', '"green"').replace(
        'name = "Otis"', 'name = "Otis"\ncolor = "teal"'), encoding="utf-8")
    house.restart(reread=True)
    assert [r["color"] for r in house.db.execute("SELECT color FROM children ORDER BY id")] == ["teal", "red", "blue"]


def test_unknown_choices_fall_back(house, parent):
    parent.post("/admin/children/2", data=WREN | {"hair": "<b>", "color": "mauve"})
    child = house.db.execute("SELECT * FROM children WHERE id = 2").fetchone()
    assert (json.loads(child["avatar"])["hair"], child["color"]) == ("short", "pink")


def test_a_signed_out_parent_is_sent_to_the_pin(house):
    house.db.execute("INSERT INTO settings VALUES ('pin_hash', 'x')")
    response = house.app.test_client().get("/admin/children/2", headers={"HX-Request": "true"})
    assert response.headers["HX-Redirect"] == "/admin/login"


@pytest.mark.parametrize("look, gear", [("season-winter", "warm"), ("season-summer", "everyday"),
                                        ("season-winter weather-storm", "rain"), ("season-spring weather-snow", "warm")])
def test_clothes_follow_the_look(look, gear):
    assert avatar.gear_for(look) == gear


@pytest.mark.parametrize("count", [1, 3, 6, 9])
def test_everyone_gets_a_place_in_every_landscape(house, count):
    kids = [{"color": "blue", "avatar": json.dumps(avatar.clean({}))} for _ in range(count)]
    with house.app.test_request_context():
        assert avatar.in_scene(kids, "") == []
        for season in theme.SEASONS:
            figures = avatar.in_scene(kids + [{"color": "red", "avatar": None}], f"season-{season} weather-sunny")
            assert len({f["x"] for f in figures}) == count and all(abs(f["x"]) < 400 for f in figures)
            assert [f["y"] for f in figures] == sorted((f["y"] for f in figures), reverse=True)  # the nearest is on top
            assert (CSS.parent / f"img/avatars/front-{season}.webp").exists()


def luminance(color):
    parts = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (p / 12.92 if p <= .04045 else ((p + .055) / 1.055) ** 2.4 for p in parts)
    return .2126 * r + .7152 * g + .0722 * b


def test_every_favorite_color_has_a_readable_palette():
    board, parents = (CSS / "board.css").read_text(), (CSS / "admin.css").read_text()
    for color in avatar.COLORS:
        text_color, soft = re.search(rf"\.{color}\s*{{--kc:#\w+; --kt:(#\w+); --ks:(#\w+)}}", board).groups()
        for front in (text_color, "#586676"):  # the name, and the dim line under it
            assert (luminance(soft) + .05) / (luminance(front) + .05) >= 4.5, color
        assert f".{color}{{--kc:" in parents
