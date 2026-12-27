"""A copy of the whole board in one file, and putting such a file back.

Restoring takes two steps: a file is checked and kept beside the database, and once a parent has seen what is
in it, it replaces everything. A copy of what it replaces stays in the data folder.
"""

import hashlib
import shutil
import sqlite3
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from .db import SCHEMA, SCHEMA_VERSION, connect, get_setting, prepare, set_setting
from .services import rules

MAX_BYTES = 64 * 1024 * 1024
SECRETS = ("pin_hash", "secret_key")  # never in a backup; a restore keeps those in use
CHECKED = "restore-checked.db"        # the file a parent is looking at
COPIES = "chores-before-*.db"         # made before a restore and before an upgrade


class BackupError(Exception):
    """The file cannot be restored. The message is shown to parents."""


def save(db: sqlite3.Connection, path: Path) -> None:
    """Write a copy without the PIN and the key that signs parents in."""
    db.execute("VACUUM INTO ?", (str(path),))
    copy = connect(path)
    try:
        copy.execute(f"DELETE FROM settings WHERE key IN ({','.join('?' * len(SECRETS))})", SECRETS)
        copy.execute("VACUUM")  # leaves no trace of them in the file
    finally:
        copy.close()


def download(db: sqlite3.Connection) -> bytes:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "backup.db"
        save(db, path)
        return path.read_bytes()


def copies(folder: Path) -> list[Path]:
    """The copies on the server, newest first."""
    return sorted(folder.glob(COPIES), key=lambda p: p.stat().st_mtime, reverse=True)


def check(source, folder: Path) -> None:
    """Keep a file for the parent to look at, if it is a board this version can open. Older ones are upgraded.
    source is an open binary file."""
    with tempfile.TemporaryDirectory(dir=folder, prefix="restore-") as work:
        path = Path(work) / "chores.db"
        with path.open("wb") as target:
            shutil.copyfileobj(source, target)
        try:
            db = connect(path)
            try:
                _require_board(db)
                prepare(db)
                _require_complete(db)
                db.execute("PRAGMA journal_mode = DELETE")  # everything in the one file
                db.execute("PRAGMA page_size = 4096")  # SQLite's default: it must be the same to be copied over the board
                db.execute("VACUUM")
            finally:
                db.close()
        except sqlite3.Error:
            raise BackupError("That file is not a chore board backup, or it is damaged.") from None
        path.replace(folder / CHECKED)


def _require_board(db) -> None:
    db.execute("PRAGMA trusted_schema = OFF")
    names = {r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if not {"children", "tasks", "completions", "ledger", "settings"} <= names or version < 1:
        raise BackupError("That file is not a chore board backup.")
    if version > SCHEMA_VERSION:
        raise BackupError("That backup was made by a newer version of the app. Update the app first.")
    if db.execute("SELECT 1 FROM sqlite_master WHERE type IN ('trigger', 'view')").fetchone():
        raise BackupError("That file holds more than a chore board, so it is not restored.")
    if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise BackupError("That file is damaged.")


def _require_complete(db) -> None:
    """Every table and column of a new board must be there, and every row it refers to."""
    fresh = sqlite3.connect(":memory:")
    try:
        fresh.executescript(SCHEMA.read_text(encoding="utf-8"))
        missing = _columns(fresh) - _columns(db)
    finally:
        fresh.close()
    if missing or db.execute("PRAGMA foreign_key_check").fetchone():
        raise BackupError("Parts of that backup are missing.")


def _columns(db) -> set[tuple]:
    return {tuple(r) for r in db.execute("SELECT m.name, c.name FROM sqlite_master m, pragma_table_info(m.name) c "
                                         "WHERE m.type = 'table'")}


def checked(folder: Path) -> dict | None:
    """What is in the file the parent is looking at. "mark" tells one file from another."""
    path = folder / CHECKED
    if not path.exists():
        return None
    db = connect(path)
    try:
        return summary(db) | {"mark": _mark(path)}
    finally:
        db.close()


def _mark(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def forget(folder: Path) -> None:
    (folder / CHECKED).unlink(missing_ok=True)


def summary(db) -> dict:
    """Enough to recognise a family and a moment."""
    return {
        "family": get_setting(db, "family_name", "Our family"),
        "last": db.execute("SELECT MAX(at) FROM (SELECT MAX(created_at) AS at FROM ledger "
                           "UNION ALL SELECT MAX(created_at) FROM completions)").fetchone()[0],
        "kids": [dict(k, balance=rules.balance(db, k["id"])) for k in
                 db.execute("SELECT * FROM children WHERE active = 1 ORDER BY sort, id").fetchall()],
        "jobs": db.execute("SELECT (SELECT COUNT(*) FROM tasks WHERE active = 1) + "
                           "(SELECT COUNT(*) FROM routines WHERE active = 1)").fetchone()[0],
        "lines": db.execute("SELECT COUNT(*) FROM ledger").fetchone()[0],
    }


def _rest_heroes(db, now: datetime) -> None:
    """The days from the last change to yesterday are days off for the hero pages."""
    last = summary(db)["last"]
    first, yesterday = last and rules.from_utc(last, now).date(), now.date() - timedelta(days=1)
    if last and first <= yesterday:
        db.execute("INSERT INTO hero_rests (child_id, first_on, last_on) SELECT id, ?, ? FROM children",
                   (first.isoformat(), yesterday.isoformat()))


def restore(live: sqlite3.Connection, folder: Path, mark: str, now: datetime) -> Path:
    """Replace everything with the checked file. Returns the copy of what was there.

    The PIN stays the one in use, and parents stay signed in. The time since the backup is not swept, so nothing
    from those days counts as missed or costs a hero a heart."""
    path = folder / CHECKED
    if not path.exists() or _mark(path) != mark:
        raise BackupError("That file is no longer here. Choose it again.")
    copy = folder / f"chores-before-restore-{now:%Y-%m-%d-%H%M%S}.db"
    copy.unlink(missing_ok=True)
    save(live, copy)
    new = connect(path)
    try:
        for key in SECRETS:
            set_setting(new, key, get_setting(live, key))
        set_setting(new, "swept_until", max(get_setting(new, "swept_until") or "", rules.to_utc(now - rules.GRACE)))
        set_setting(new, "setup_read", "1")  # a backup from before this mark must not take setup.toml's word again
        _rest_heroes(new, now)
        new.backup(live)  # one transaction: other pages see the old board or the new one
    finally:
        new.close()
    forget(folder)
    return copy
