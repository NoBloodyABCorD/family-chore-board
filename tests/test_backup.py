"""Backup files, and putting them back."""

import io
import sqlite3
from datetime import timedelta

import pytest
from conftest import DAY, at
from test_pages import VERSION_3, client, parent, text  # noqa: F401  (fixtures)

from app import backup
from app.db import connect
from app.services import hero, rules


def send(parent, data):
    return text(parent.post("/admin/backup/check", data={"file": (io.BytesIO(data), "backup.db")}, follow_redirects=True))


def mark(page):
    return page.split('name="mark" value="')[1].split('"')[0]


def edited(house, sql):
    """A backup of the board, changed."""
    path = house.folder / "edited.db"
    backup.save(house.db, path)
    db = connect(path)
    db.execute("PRAGMA foreign_keys = OFF")
    db.executescript(sql)
    db.close()
    return path.read_bytes()


def test_a_backup_brings_everything_back(house, parent):
    house.earn(1, 20, at(9))
    response = parent.get("/admin/backup/download")
    assert response.headers["Content-Disposition"] == "attachment; filename=chore-board-2026-12-30.db"
    file = response.data
    house.earn(1, 7, at(10))
    house.db.execute("UPDATE children SET name = 'Nobody' WHERE id = 2")
    page = send(parent, file)
    assert "Replace the board with this backup?" in page and "20<svg" in page and "27<svg" in page
    assert house.balance(1) == 27  # nothing has changed yet
    page = text(parent.post("/admin/backup/restore", data={"mark": mark(page)}, follow_redirects=True))
    assert "The backup is on the board" in page and "Before a restore" in page
    assert house.balance(1) == 20 and "Wren" in text(parent.get("/")) and "Nobody" not in text(parent.get("/"))
    assert house.scalar("PRAGMA journal_mode") == "wal"

    copy = backup.copies(house.folder)[0].name  # and back again
    page = text(parent.post("/admin/backup/check", data={"copy": copy}, follow_redirects=True))
    parent.post("/admin/backup/restore", data={"mark": mark(page)})
    assert house.balance(1) == 27


def test_the_pin_is_not_in_a_backup_and_stays_as_it_is(house, parent):
    secrets = [house.scalar("SELECT value FROM settings WHERE key = ?", key) for key in backup.SECRETS]
    file = parent.get("/admin/backup/download").data
    assert not any(secret.encode() in file for secret in secrets)
    other = secrets[0][:-4] + "abcd"
    file = edited(house, f"INSERT INTO settings VALUES ('pin_hash', '{other}'), ('secret_key', 'known')")
    parent.post("/admin/backup/restore", data={"mark": mark(send(parent, file))})
    assert [house.scalar("SELECT value FROM settings WHERE key = ?", key) for key in backup.SECRETS] == secrets
    assert parent.get("/admin").status_code == 200
    house.restart()
    assert house.app.secret_key == secrets[1]


def test_a_new_server_starts_from_a_backup(house, parent, tmp_path):
    house.earn(1, 20, at(9))
    file = parent.get("/admin/backup/download").data
    house.folder = tmp_path / "new"
    house.restart()
    new = house.app.test_client()
    new.post("/admin/setup", data={"pin": "1357", "again": "1357"})
    assert "/admin/backup" in text(new.get("/admin", follow_redirects=True))
    page = send(new, file)
    assert "No children." in page
    new.post("/admin/backup/restore", data={"mark": mark(page)})
    assert "Otis" in text(new.get("/admin")) and house.app.config["ZONE"].key == "America/New_York"


def test_a_restore_does_not_read_the_setup_file_again(house, parent):
    file = edited(house, "DELETE FROM settings WHERE key = 'setup_read'; UPDATE children SET name = 'Otto' WHERE id = 1")
    parent.post("/admin/backup/restore", data={"mark": mark(send(parent, file))})
    house.restart()
    assert house.scalar("SELECT name FROM children WHERE id = 1") == "Otto"


def test_a_backup_copied_into_the_folder_by_hand_starts(house, tmp_path):
    new = tmp_path / "new"
    new.mkdir()
    backup.save(house.db, new / "chores.db")
    house.folder = new
    house.restart()
    assert house.app.secret_key and house.app.test_client().get("/admin/setup").status_code == 200


def test_the_days_since_the_backup_are_not_missed(house, parent):
    house.db.execute("UPDATE settings SET value = '2026-12-30' WHERE key = 'heroes_since'")
    job = house.task(1, due_time="18:00", miss_penalty=3)
    house.earn(1, 20, at(9))
    file = parent.get("/admin/backup/download").data
    house.now = at(20, day=DAY + timedelta(days=9))
    parent.get("/")
    parent.post("/admin/backup/restore", data={"mark": mark(send(parent, file))})
    parent.get("/")
    assert (house.scalar("SELECT COUNT(*) FROM misses"), house.balance(1)) == (0, 20)
    assert hero.hearts(house.db, 1, house.now.date())["left"] == hero.HEARTS
    assert rules.running_goals(house.db, house.now)  # the weekly goal has moved on to this week
    house.now += timedelta(days=1)
    parent.get("/")
    assert [r["task_id"] for r in house.db.execute("SELECT * FROM misses")] == [job]


def test_a_file_with_another_page_size_is_restored(house, parent):
    house.earn(1, 20, at(9))
    file = edited(house, "PRAGMA page_size = 8192; VACUUM;")
    house.earn(1, 5, at(9))
    parent.post("/admin/backup/restore", data={"mark": mark(send(parent, file))})
    assert house.balance(1) == 20


def test_an_older_backup_is_upgraded(house, parent):
    house.earn(1, 20, at(9))
    file = edited(house, VERSION_3 + "PRAGMA user_version = 3;")
    house.earn(1, 5, at(9))
    parent.post("/admin/backup/restore", data={"mark": mark(send(parent, file))})
    assert (house.scalar("PRAGMA user_version"), house.balance(1)) == (10, 20)
    assert text(parent.get("/admin/backup")).count("Look at it") == 1


@pytest.mark.parametrize("sql, message", [
    ("PRAGMA user_version = 99", "newer version"),
    ("PRAGMA user_version = 0", "not a chore board backup"),
    ("DROP TABLE skip_days", "are missing"),
    ("UPDATE ledger SET child_id = 77", "are missing"),
    ("CREATE TRIGGER t AFTER INSERT ON ledger BEGIN DELETE FROM ledger; END", "more than a chore board"),
])
def test_other_databases_are_refused(house, parent, sql, message):
    house.earn(1, 20, at(9))
    assert message in send(parent, edited(house, sql))
    assert backup.checked(house.folder) is None and house.balance(1) == 20


def test_other_files_are_refused(house, parent, monkeypatch):
    other = sqlite3.connect(":memory:")
    other.execute("CREATE TABLE notes (text)")
    good = parent.get("/admin/backup/download").data
    for data in (b"hello" * 999, b"", other.serialize(), good[:len(good) // 2], good[:9000] + b"x" * 9000 + good[18000:]):
        page = send(parent, data)
        assert 'class="flash error"' in page and "Replace the board" not in page
    assert "Choose a backup file first." in text(parent.post("/admin/backup/check", follow_redirects=True))
    assert parent.post("/admin/backup/check", data={"copy": "../setup.toml"}).status_code == 404
    monkeypatch.setattr(backup, "MAX_BYTES", 1000)
    assert "too big" in send(parent, good)
    assert not list(house.folder.glob("restore-*"))


def test_only_the_file_the_parent_saw_is_restored(house, parent):
    file = parent.get("/admin/backup/download").data
    page = send(parent, file)
    house.earn(1, 5, at(9))
    send(parent, parent.get("/admin/backup/download").data)  # the other parent looks at another file
    assert "Choose it again" in text(parent.post("/admin/backup/restore", data={"mark": mark(page)}, follow_redirects=True))
    parent.post("/admin/backup/cancel")
    assert parent.get("/admin/backup/check").headers["Location"] == "/admin/backup"
    assert house.balance(1) == 5
