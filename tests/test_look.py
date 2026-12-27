"""Season and weather looks, and the optional weather lookup."""

import io
import json
import re
import threading
from datetime import date
from pathlib import Path

import pytest
from conftest import SETUP, at

from app import setup_file
from app.db import set_setting
from app.routes import admin
from app.services import theme, weather

APP = Path(__file__).resolve().parent.parent / "app"
HTMX = {"HX-Request": "true"}


@pytest.fixture(autouse=True)
def no_lookups(monkeypatch):
    weather._state.update(asked=None, found=None, look=None)
    monkeypatch.setattr(weather.urllib.request, "urlopen", lambda *a, **k: pytest.fail("no lookup expected"))


def use_look(house, **look):
    set_setting(house.db, "look", json.dumps(look))


def run_threads():
    for thread in threading.enumerate():
        if thread.daemon and thread is not threading.current_thread():
            thread.join(2)


@pytest.mark.parametrize("day, north, south", [
    (date(2027, 2, 28), "winter", "summer"), (date(2027, 3, 1), "spring", "autumn"),
    (date(2027, 6, 1), "summer", "winter"), (date(2027, 11, 30), "autumn", "spring"), (date(2027, 12, 1), "winter", "summer")])
def test_seasons_follow_the_date(day, north, south):
    assert (theme.season_for(day), theme.season_for(day, "south")) == (north, south)


def test_board_wears_the_look_and_reloads_when_it_changes(house):
    house.now = at(17)
    client = house.app.test_client()
    page = client.get("/").get_data(as_text=True)
    assert '<body class="season-winter">' in page
    url = re.search(r'hx-get="(/board/live[^"]+)"', page).group(1).replace("&amp;", "&")
    assert "HX-Refresh" not in client.get(url, headers=HTMX).headers
    set_setting(house.db, "weather_look", "snow")
    assert client.get(url, headers=HTMX).headers["HX-Refresh"] == "true"
    page = client.get("/").get_data(as_text=True)
    assert '<body class="season-winter weather-snow">' in page
    url = re.search(r'hx-get="(/board/live[^"]+)"', page).group(1).replace("&amp;", "&")
    assert "HX-Refresh" not in client.get(url, headers=HTMX).headers
    use_look(house, season="off")
    page = client.get("/").get_data(as_text=True)
    assert "<body>" in page and "seasons.css" not in page


def test_parents_pick_the_weather(house):
    house.now = at(17)
    client = house.app.test_client()
    client.post("/admin/weather", data={"weather": "rain"})
    assert theme.body_classes(house.db, house.now.date()) == "season-winter"  # not signed in
    admin._tries.clear()
    client.post("/admin/setup", data={"pin": "2468", "again": "2468"})
    client.post("/admin/weather", data={"weather": "rain"})
    assert theme.body_classes(house.db, house.now.date()) == "season-winter weather-rain"
    assert client.post("/admin/weather", data={"weather": "frogs"}).status_code == 400
    client.post("/admin/weather", data={"weather": ""})
    assert theme.body_classes(house.db, house.now.date()) == "season-winter"


def test_live_weather_runs_in_the_background_and_falls_back(house, monkeypatch):
    use_look(house, live_weather=True, latitude=12.3456, longitude=-65.4321)
    set_setting(house.db, "weather_look", "sunny")
    asked, clock = [], [1000.0]
    monkeypatch.setattr(weather.time, "monotonic", lambda: clock[0])

    def reply(url, timeout):
        asked.append(url)
        if len(asked) > 1:
            raise OSError("offline")
        return io.BytesIO(b'{"current": {"weather_code": 73, "wind_speed_10m": 9.0}}')
    monkeypatch.setattr(weather.urllib.request, "urlopen", reply)

    def look():
        classes = theme.body_classes(house.db, date(2027, 1, 7))
        run_threads()
        return classes
    assert look() == "season-winter weather-sunny"  # nothing known yet: the pick
    assert look() == "season-winter weather-snow"
    assert len(asked) == 1 and "latitude=12.3&longitude=-65.4&" in asked[0]
    clock[0] += weather.ASK_EVERY
    look()
    assert len(asked) == 2 and look() == "season-winter weather-snow"  # a failed lookup keeps the last one
    clock[0] += weather.GOOD_FOR
    assert look() == "season-winter weather-sunny"


def test_every_weather_code_has_a_look():
    codes = {"sunny": (0, 1), "cloudy": (2, 3, 45, 48), "snow": (71, 73, 75, 77, 85, 86), "storm": (95, 96, 97, 99),
             "rain": (51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82)}
    for look, group in codes.items():
        assert {weather.look_for(code, 5) for code in group} == {look}
    assert (weather.look_for(1, 40), weather.look_for(63, 40)) == ("wind", "rain")


@pytest.mark.parametrize("block, problem", [
    ('season = "monsoon"', "season must be"), ("sunshine = 1", "unknown setting in [look]"),
    ("live_weather = true", "needs a latitude"), ("live_weather = true\nlatitude = 95\nlongitude = 0", "needs a latitude"),
    ('hemisphere = "east"', "hemisphere")])
def test_setup_file_checks_the_look(tmp_path, block, problem):
    path = tmp_path / "setup.toml"
    path.write_text(f"{SETUP}\n[look]\n{block}\n", encoding="utf-8")
    with pytest.raises(setup_file.SetupError, match=re.escape(problem)):
        setup_file.load(path)


def test_every_picture_a_theme_names_is_shipped():
    css = APP / "static/css/themes/seasons.css"
    names = re.findall(r"url\(([^)]+)\)", css.read_text(encoding="utf-8"))
    assert names and all((css.parent / name).resolve().is_file() for name in names)
    used = {Path(name).name for name in names}
    assert used == {p.name for p in (APP / "static/img/themes").iterdir()}
