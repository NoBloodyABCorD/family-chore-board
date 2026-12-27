"""Optional live weather from Open-Meteo, off unless a parent turns it on.

The server asks, never the screen showing the board, and sends only the location rounded to about 10 km. No account or key.
Lookups run in a background thread, so the board never waits for them.
Free for non-commercial use. The data is CC BY 4.0: credit Open-Meteo.com where it is used.
"""

import json
import logging
import threading
import time
import urllib.request

LOOKS = ("sunny", "cloudy", "rain", "storm", "snow", "wind")
URL = "https://api.open-meteo.com/v1/forecast?latitude={:.1f}&longitude={:.1f}&current=weather_code,wind_speed_10m"
ASK_EVERY = 30 * 60      # seconds between lookups, also after a failed one
GOOD_FOR = 3 * 60 * 60   # a look older than this is dropped
WINDY = 35               # km/h; a dry day at or above this shows the wind look

_lock = threading.Lock()
_state = {"asked": None, "found": None, "look": None}  # times from time.monotonic()


def look_for(code: int, wind: float) -> str:
    """WMO weather code and wind speed in km/h -> one of LOOKS."""
    if code >= 95:
        return "storm"
    if code in (71, 73, 75, 77, 85, 86):
        return "snow"
    if code >= 51:  # drizzle, rain, freezing rain, showers
        return "rain"
    if wind >= WINDY:
        return "wind"
    return "sunny" if code <= 1 else "cloudy"  # 2 and 3 are cloud, 45 and 48 fog


def fetch(latitude: float, longitude: float) -> str:
    with urllib.request.urlopen(URL.format(latitude, longitude), timeout=10) as reply:
        now = json.load(reply)["current"]
    return look_for(now["weather_code"], now["wind_speed_10m"])


def _update(latitude, longitude):
    try:
        look = fetch(latitude, longitude)
    except (OSError, ValueError, KeyError, TypeError) as error:
        logging.getLogger(__name__).warning("No weather this time: %s", error)
        return
    with _lock:
        _state.update(found=time.monotonic(), look=look)


def forget() -> None:
    """The location changed: look again at the next chance."""
    with _lock:
        _state.update(asked=None, found=None, look=None)


def current(latitude: float, longitude: float) -> str | None:
    """The last look found, or None. Starts a new lookup in the background when one is due."""
    now = time.monotonic()
    with _lock:
        due = _state["asked"] is None or now - _state["asked"] >= ASK_EVERY
        if due:
            _state["asked"] = now
        fresh = _state["found"] is not None and now - _state["found"] < GOOD_FOR
        look = _state["look"] if fresh else None
    if due:
        threading.Thread(target=_update, args=(latitude, longitude), daemon=True).start()
    return look
