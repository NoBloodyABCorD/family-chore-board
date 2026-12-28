"""SQLite connection, schema and settings."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from flask import current_app, g

SCHEMA = Path(__file__).with_name("schema.sql")
SCHEMA_VERSION = 11
UPGRADES = {  # from this version to the next
    1: ("ALTER TABLE family_goals ADD COLUMN tiers TEXT NOT NULL DEFAULT '[]'",
        "DROP INDEX one_goal_per_start",
        "UPDATE family_goals SET repeats_weekly = 0 WHERE id <> "
        "(SELECT id FROM family_goals WHERE active = 1 ORDER BY starts_on DESC LIMIT 1)"),
    2: ("ALTER TABLE tasks ADD COLUMN day_types TEXT",
        "ALTER TABLE routines ADD COLUMN day_types TEXT",
        """CREATE TABLE child_week (
  child_id INTEGER NOT NULL REFERENCES children(id),
  weekday  INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
  day_type TEXT NOT NULL CHECK (day_type IN ('school','daycare')),
  PRIMARY KEY (child_id, weekday)
)""",
        """CREATE TABLE day_changes (
  id       INTEGER PRIMARY KEY,
  child_id INTEGER NOT NULL REFERENCES children(id),
  first_on TEXT NOT NULL,
  last_on  TEXT NOT NULL,
  day_type TEXT NOT NULL CHECK (day_type IN ('home','school','daycare')),
  CHECK (last_on >= first_on)
)"""),
    3: ("""CREATE TABLE task_options (
  id      INTEGER PRIMARY KEY,
  task_id INTEGER NOT NULL REFERENCES tasks(id),
  title   TEXT NOT NULL,
  icon    TEXT,
  points  INTEGER NOT NULL CHECK (points >= 0),
  sort    INTEGER NOT NULL DEFAULT 0,
  active  INTEGER NOT NULL DEFAULT 1
)""",
        "ALTER TABLE completions ADD COLUMN option_id INTEGER REFERENCES task_options(id)"),
    4: ("ALTER TABLE children ADD COLUMN hero_theme TEXT NOT NULL DEFAULT 'knight'",
        """CREATE TABLE hero_targets (
  child_id INTEGER NOT NULL REFERENCES children(id),
  from_on  TEXT NOT NULL,
  stars    INTEGER NOT NULL CHECK (stars >= 0),
  PRIMARY KEY (child_id, from_on)
)""",
        """CREATE TABLE hero_rests (
  id       INTEGER PRIMARY KEY,
  child_id INTEGER NOT NULL REFERENCES children(id),
  first_on TEXT NOT NULL,
  last_on  TEXT NOT NULL,
  CHECK (last_on >= first_on)
)""",
        """CREATE TABLE perks (
  id     INTEGER PRIMARY KEY,
  title  TEXT NOT NULL,
  icon   TEXT,
  level  INTEGER NOT NULL CHECK (level > 1),
  active INTEGER NOT NULL DEFAULT 1
)""",
        """CREATE TABLE perks_given (
  perk_id  INTEGER NOT NULL REFERENCES perks(id),
  child_id INTEGER NOT NULL REFERENCES children(id),
  given_at TEXT NOT NULL,
  PRIMARY KEY (perk_id, child_id)
)"""),
    5: ("ALTER TABLE tasks ADD COLUMN from_time TEXT",
        "ALTER TABLE quest_claims ADD COLUMN on_date TEXT",
        "DROP INDEX one_live_claim",
        "CREATE UNIQUE INDEX one_live_claim ON quest_claims(quest_id, child_id, COALESCE(on_date, '')) WHERE released_at IS NULL"),
    6: ("""CREATE TABLE saved_jobs (
  id       INTEGER PRIMARY KEY,
  title    TEXT NOT NULL,
  icon     TEXT,
  points   INTEGER NOT NULL CHECK (points >= 0),
  minutes  INTEGER CHECK (minutes > 0),
  category TEXT,
  active   INTEGER NOT NULL DEFAULT 1
)""",
        "ALTER TABLE tasks ADD COLUMN saved_job_id INTEGER REFERENCES saved_jobs(id)"),
    7: ("""CREATE TABLE task_extras (
  id      INTEGER PRIMARY KEY,
  task_id INTEGER NOT NULL REFERENCES tasks(id),
  title   TEXT NOT NULL,
  icon    TEXT,
  points  INTEGER NOT NULL CHECK (points >= 0),
  sort    INTEGER NOT NULL DEFAULT 0,
  active  INTEGER NOT NULL DEFAULT 1
)""",
        """CREATE TABLE completion_extras (
  completion_id INTEGER NOT NULL REFERENCES completions(id),
  extra_id      INTEGER NOT NULL REFERENCES task_extras(id),
  points        INTEGER NOT NULL CHECK (points >= 0),
  granted       INTEGER NOT NULL DEFAULT 1,
  tapped_at     TEXT NOT NULL,
  PRIMARY KEY (completion_id, extra_id)
)"""),
    8: ("ALTER TABLE perks ADD COLUMN refill INTEGER CHECK (refill >= 0)",
        # Big perks get their own number of good days, the small ones share one pick.
        "UPDATE perks SET refill = CASE WHEN level >= 20 THEN 180 WHEN level >= 15 THEN 90 ELSE 60 END WHERE level >= 10",
        """CREATE TABLE perk_uses (
  id       INTEGER PRIMARY KEY,
  perk_id  INTEGER NOT NULL REFERENCES perks(id),
  child_id INTEGER NOT NULL REFERENCES children(id),
  first    INTEGER NOT NULL DEFAULT 0,
  given_at TEXT
)""",
        "INSERT INTO perk_uses (perk_id, child_id, first, given_at) SELECT perk_id, child_id, 1, given_at FROM perks_given ORDER BY given_at",
        "DROP TABLE perks_given"),
    9: ("ALTER TABLE tasks ADD COLUMN happens TEXT CHECK (happens IN ('once','each'))",
        "ALTER TABLE completions ADD COLUMN nth INTEGER NOT NULL DEFAULT 1",
        "DROP INDEX one_task_tap",
        "CREATE UNIQUE INDEX one_task_tap ON completions(task_id, on_date, nth) WHERE task_id IS NOT NULL AND status <> 'rejected'"),
    10: ("ALTER TABLE routines ADD COLUMN from_time TEXT",),
}


def connect(path) -> sqlite3.Connection:
    # isolation_level=None: transactions are opened explicitly with write().
    db = sqlite3.connect(path, timeout=5, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def prepare(db: sqlite3.Connection) -> None:
    """Create the tables in a new file, upgrade an older one, and refuse a file this version does not know."""
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == 0:
        db.executescript(SCHEMA.read_text(encoding="utf-8"))
    elif version in UPGRADES:
        _upgrade(db, version)
    elif version != SCHEMA_VERSION:
        raise RuntimeError(f"chores.db has version {version}; this app needs {SCHEMA_VERSION}")


def _upgrade(db: sqlite3.Connection, version: int) -> None:
    """Keep a copy of the file as it was, then change it in one transaction."""
    file = Path(db.execute("PRAGMA database_list").fetchone()["file"])
    copy = file.with_name(f"{file.stem}-before-version-{SCHEMA_VERSION}{file.suffix}")
    copy.unlink(missing_ok=True)  # left by an upgrade that did not finish
    db.execute("VACUUM INTO ?", (str(copy),))
    with write(db):
        for number in range(version, SCHEMA_VERSION):
            for statement in UPGRADES[number]:
                db.execute(statement)
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def get_db() -> sqlite3.Connection:
    """This request's connection."""
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(_error=None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


@contextmanager
def write(db: sqlite3.Connection):
    """A write transaction. Taking the lock first makes check-then-insert safe."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")


def get_setting(db, key: str, default: str | None = None) -> str | None:
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(db, key: str, value: str) -> None:
    db.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
               "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, value))
