"""Chore board: a self-hosted board of children's jobs, with a PIN-protected parent admin."""

import hashlib
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import click
from flask import Flask, abort, request

from . import db as database
from . import setup_file
from .services import avatar, family, hero, quests

# Pages may load only the app's own files. 'unsafe-inline' covers the width of progress bars.
CONTENT_POLICY = ("default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                  "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


def create_app(config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.update(
        DATA_DIR=os.environ.get("CHORE_DATA", "data"),
        UTCNOW=lambda: datetime.now(UTC),  # replaced in tests
        SESSION_COOKIE_NAME="chore_admin",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        MAX_CONTENT_LENGTH=256 * 1024,
    )
    app.config.update(config or {})
    app.jinja_env.trim_blocks = app.jinja_env.lstrip_blocks = True

    data_dir = Path(app.config["DATA_DIR"]).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    app.config["DATABASE"] = str(data_dir / "chores.db")
    prepare_data(app)

    build = _build_id(app)
    app.config["BUILD"] = build
    app.context_processor(lambda: {"build": build})
    app.jinja_env.globals["avatar_url"] = avatar.child_address
    app.teardown_appcontext(database.close_db)
    app.before_request(_refuse_other_sites)
    app.after_request(_headers)

    from .routes import admin, board, household  # noqa: F401 - household adds its pages to admin
    app.register_blueprint(board.bp)
    app.register_blueprint(admin.bp)
    app.cli.add_command(_reset_pin)
    app.get("/healthz")(lambda: "ok")
    return app


def prepare_data(app: Flask) -> None:
    """Bring the database and the settings taken from it up to date. Runs at the start and after a restore."""
    setup_path = Path(app.config["DATABASE"]).with_name("setup.toml")
    db = database.connect(app.config["DATABASE"])
    try:
        database.prepare(db)
        # The file is read once. After that the parent pages decide, and a restart must not undo what was changed there.
        first = database.get_setting(db, "setup_read") is None
        setup = setup_file.load(setup_path) if first and setup_path.exists() else None
        zone = ZoneInfo(setup["timezone"] if setup else database.get_setting(db, "timezone", "UTC"))
        app.config["ZONE"] = zone
        now = app.config["UTCNOW"]().astimezone(zone)
        if database.get_setting(db, "swept_until") is None:
            database.set_setting(db, "swept_until", now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
        if database.get_setting(db, "secret_key") is None:  # new, or a backup copied here by hand
            database.set_setting(db, "secret_key", secrets.token_hex(32))
        quests.add_first_badges(db)
        hero.start(db, now.date())
        app.secret_key = database.get_setting(db, "secret_key")
        if setup:
            setup_file.apply(db, setup, now)
        elif not family.is_set_up(db):
            app.logger.warning("Nobody is set up yet. Open /admin to choose a PIN and add the children.")
    finally:
        db.close()


def _build_id(app: Flask) -> str:
    """Changes when a page or stylesheet does, so a screen left open picks up a new version."""
    digest = hashlib.sha256()
    for folder in (app.static_folder, Path(app.root_path) / app.template_folder):
        for path in sorted(Path(folder).rglob("*")):
            if path.is_file():
                digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


def _refuse_other_sites():
    """Another web page must not be able to post here from someone's browser."""
    origin = request.headers.get("Origin")
    if request.method == "POST" and origin and urlsplit(origin).netloc != request.host:
        abort(403)


def _headers(response):
    response.headers["Content-Security-Policy"] = CONTENT_POLICY
    response.headers["X-Content-Type-Options"] = "nosniff"
    if request.endpoint in ("static", "board.avatar") and response.status_code < 400:
        response.cache_control.no_cache = None
        response.cache_control.public = True
        response.cache_control.max_age = 31536000 if "v" in request.args else 3600
    else:
        response.cache_control.no_store = True
    return response


@click.command("reset-pin")
def _reset_pin():
    """Forget the parent PIN and sign everyone out. The admin page then asks for a new one."""
    db = database.get_db()
    db.execute("DELETE FROM settings WHERE key = 'pin_hash'")
    click.echo("The PIN is cleared. Open /admin to set a new one.")
