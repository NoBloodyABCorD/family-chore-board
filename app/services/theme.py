"""The board's look: a season from the date, and a weather look from a parent's pick or the live weather."""

import json

from ..db import get_setting
from . import weather

SEASONS = ("spring", "summer", "autumn", "winter")
WEATHERS = weather.LOOKS
DEFAULTS = {"season": "auto", "hemisphere": "north", "live_weather": False, "latitude": None, "longitude": None}


def settings(db) -> dict:
    return DEFAULTS | json.loads(get_setting(db, "look", "{}"))


def season_for(day, hemisphere="north") -> str:
    """Whole-month seasons: spring is March to May in the north, September to November in the south."""
    return SEASONS[((day.month - 3) % 12 // 3 + (2 if hemisphere == "south" else 0)) % 4]


def body_classes(db, day) -> str:
    """Classes for <body>, or "" for the plain board."""
    look = settings(db)
    if look["season"] == "off":
        return ""
    season = season_for(day, look["hemisphere"]) if look["season"] == "auto" else look["season"]
    sky = weather.current(look["latitude"], look["longitude"]) if look["live_weather"] else None
    sky = sky or get_setting(db, "weather_look", "")
    return f"season-{season}" + (f" weather-{sky}" if sky in WEATHERS else "")
