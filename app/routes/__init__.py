"""Pages. Each request gets the household's time and an up-to-date database."""

from datetime import datetime

from flask import current_app

from ..db import get_db
from ..services import rules


def current() -> tuple:
    """(database, now), after recording any deadline that has passed."""
    db = get_db()
    now: datetime = current_app.config["UTCNOW"]().astimezone(current_app.config["ZONE"])
    rules.sweep(db, now)
    return db, now
