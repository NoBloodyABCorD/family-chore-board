"""The parent pages. One shared PIN; everything except setup and login needs it."""

import datetime as dt
import hashlib
import json
import threading
import time
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path

from flask import (Blueprint, Response, abort, current_app, flash, redirect, render_template, request, session, url_for)
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.security import check_password_hash, generate_password_hash

from .. import backup as backups
from .. import prepare_data
from ..db import get_db, get_setting, set_setting, write
from ..services import avatar, board_view, family, forms, hero, quests, rules, saved, theme
from ..services.rules import RuleError
from . import current

bp = Blueprint("admin", __name__, url_prefix="/admin")

SHORT_SESSION = timedelta(minutes=10)  # a shared screen: signed out soon after the last page
LONG_SESSION = timedelta(days=30)      # "keep me signed in", for a parent's own phone
# Open before the board is set up, so that a new server can start from a backup.
RESTORE_PAGES = ("admin.backup", "admin.check_backup", "admin.confirm_restore", "admin.cancel_restore", "admin.restore_backup")
MAX_TRIES, LOCK_SECONDS = 5, 300

_tries: dict[str, tuple[int, float]] = {}  # address -> (wrong PINs, time of the last one)
_tries_lock = threading.Lock()


# PIN and session -----------------------------------------------------------------

def pin_mark(pin_hash: str) -> str:
    """Kept in the session, so changing or clearing the PIN signs everyone out."""
    return hashlib.sha256(pin_hash.encode()).hexdigest()[:16]


@bp.before_request
def require_pin():
    pin_hash = get_setting(get_db(), "pin_hash")
    if request.endpoint in ("admin.setup", "admin.login"):
        return None
    if pin_hash is None:
        return redirect(url_for("admin.setup"))
    if session.get("pin") != pin_mark(pin_hash) or session.get("until", 0) < time.time():
        session.clear()
        if "HX-Request" in request.headers:  # part of a page: send the whole page to the PIN
            return "", 204, {"HX-Redirect": url_for("admin.login")}
        return redirect(url_for("admin.login"))
    if not session.get("keep"):
        session["until"] = time.time() + SHORT_SESSION.total_seconds()
    if request.endpoint not in ("admin.start", "admin.logout", *RESTORE_PAGES) and not family.is_set_up(get_db()):
        return redirect(url_for("admin.start"))
    return None


def sign_in(pin_hash: str, keep: bool) -> None:
    length = LONG_SESSION if keep else SHORT_SESSION
    session.clear()
    current_app.permanent_session_lifetime = LONG_SESSION  # the cookie; "until" is what counts
    session.permanent = keep
    session.update(pin=pin_mark(pin_hash), until=time.time() + length.total_seconds(), keep=keep)


@bp.route("/setup", methods=["GET", "POST"])
def setup():
    db = get_db()
    if get_setting(db, "pin_hash"):
        return redirect(url_for("admin.login"))
    if request.method == "POST":
        pin = request.form.get("pin", "")
        if not (pin.isascii() and pin.isdigit() and 4 <= len(pin) <= 12):
            flash("Use 4 to 12 digits.", "error")
        elif pin != request.form.get("again"):
            flash("The two PINs are not the same.", "error")
        else:
            pin_hash = generate_password_hash(pin)
            with write(db):
                if get_setting(db, "pin_hash"):
                    abort(409)
                set_setting(db, "pin_hash", pin_hash)
            sign_in(pin_hash, bool(request.form.get("keep")))
            return redirect(url_for("admin.index"))
    return render_template("admin/pin.html", first=True)


@bp.route("/login", methods=["GET", "POST"])
def login():
    pin_hash = get_setting(get_db(), "pin_hash")
    if pin_hash is None:
        return redirect(url_for("admin.setup"))
    if request.method == "POST":
        with _tries_lock:  # one at a time, so parallel guesses cannot slip past the count
            wrong, last = _tries.get(request.remote_addr, (0, 0.0))
            if time.time() - last > LOCK_SECONDS:
                wrong = 0
            if wrong >= MAX_TRIES:
                flash("Too many tries. Wait 5 minutes.", "error")
                return render_template("admin/pin.html", first=False), 429
            if check_password_hash(pin_hash, request.form.get("pin", "")):
                _tries.pop(request.remote_addr, None)
                sign_in(pin_hash, bool(request.form.get("keep")))
                return redirect(url_for("admin.index"))
            _tries[request.remote_addr] = (wrong + 1, time.time())
        flash("That is not the PIN.", "error")
    return render_template("admin/pin.html", first=False)


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("board.home"))


# Front page: what is waiting -------------------------------------------------------

def act(action, *args, done: str | None = None, undo=None):
    """Run one rule and go back to the front page, with the reason if it was refused, or a button to undo it."""
    db, now = current()
    try:
        row = action(db, *args, now)
        if undo:
            text = f"{'Given to' if callable(undo) else 'Approved for'} {row['name']}: {row['title']}"
            flash({"text": text, "undo": undo(row) if callable(undo) else undo}, "undo")
        elif done:
            flash(done)
    except RuleError as error:
        flash(str(error), "error")
    return redirect(url_for("admin.index"))


@bp.get("")
def index():
    db, now = current()
    today = now.date()
    taps = [dict(row, when=when(row["created_at"], now), late=is_late(db, row, now), **extras_of(db, row)) for row in db.execute(
        """SELECT c.id, c.on_date, c.value, c.created_at, c.task_id, k.name, k.color, k.avatar,
                  COALESCE(t.title || COALESCE(': ' || o.title, ''), s.title) AS title, COALESCE(t.icon, s.icon, '⭐') AS icon
           FROM completions c JOIN children k ON k.id = c.child_id
           LEFT JOIN quest_claims q ON q.id = c.claim_id LEFT JOIN tasks t ON t.id = COALESCE(c.task_id, q.quest_id)
           LEFT JOIN routine_steps s ON s.id = c.step_id
           LEFT JOIN task_options o ON o.id = c.option_id
           WHERE c.status = 'pending' ORDER BY c.created_at""")]
    requests = [dict(row, when=when(row["requested_at"], now), balance=rules.balance(db, row["child_id"]))
                for row in db.execute(
        """SELECT d.*, k.name, k.color, k.avatar, r.title, COALESCE(r.icon, '🎁') AS icon FROM redemptions d
           JOIN children k ON k.id = d.child_id JOIN rewards r ON r.id = d.reward_id
           WHERE d.status = 'pending' ORDER BY d.requested_at""")]
    misses = [dict(row, day=day(row["on_date"], today)) for row in db.execute(
        """SELECT m.id, m.on_date, k.name, k.color, k.avatar, t.title, COALESCE(t.icon, '⭐') AS icon,
                  -COALESCE((SELECT delta FROM ledger WHERE ref_type = 'miss' AND ref_id = m.id AND delta < 0), 0) AS taken
           FROM misses m JOIN children k ON k.id = m.child_id JOIN tasks t ON t.id = m.task_id
           WHERE m.forgiven_at IS NULL AND m.on_date >= ? ORDER BY m.on_date DESC, m.id DESC""",
        ((today - timedelta(days=6)).isoformat(),))]
    skip_days = [dict(row, day=day(row["on_date"], today)) for row in db.execute(
        "SELECT * FROM skip_days WHERE on_date >= ? ORDER BY on_date", (today.isoformat(),))]
    kids = [dict(k, balance=rules.balance(db, k["id"]), day=board_view.day_tag(db, k["id"], today))
            for k in board_view.children(db)]
    day_changes = [dict(row, icon=board_view.DAY_ICONS[row["day_type"]], days=day_span(row["first_on"], row["last_on"], today))
                   for row in db.execute(
        """SELECT first_on, last_on, day_type, group_concat(id) AS ids, group_concat(name, ', ') AS names
           FROM (SELECT d.*, k.name FROM day_changes d JOIN children k ON k.id = d.child_id AND k.active = 1
                 WHERE d.last_on >= ? ORDER BY k.sort, d.id)
           GROUP BY first_on, last_on, day_type ORDER BY first_on, MIN(id)""", (today.isoformat(),))]
    goals = [{"when": f"{'Until' if goal['ends_on'] >= today.isoformat() else 'Ended'} "
                      f"{day(goal['ends_on'], today)}",
              "earned": rules.goal_progress(db, goal), "tiers": rules.goal_tiers(goal)}
             for goal in rules.running_goals(db, now) + rules.ended_goals(db, now)]
    perks = [dict(p, child=k) for k in kids for p in hero.perks(db, k["id"], hero.level_at(hero.stars_earned(db, k["id"])), now)
             if p["state"] in ("ready", "picked")]
    nothing_to_do = not db.execute("SELECT 1 FROM tasks UNION ALL SELECT 1 FROM routines").fetchone()
    return render_template("admin/index.html", nothing_to_do=nothing_to_do, **put_up_parts(db, now), taps=taps, perks=perks, requests=requests, misses=misses, skip_days=skip_days,
                           goals=goals, kids=kids, day_changes=day_changes, day_picks=day_picks(today), day_types=rules.DAY_TYPES,
                           day_icons=board_view.DAY_ICONS, presets=json.loads(get_setting(db, "award_presets", "[]")),
                           adjust=session.pop("adjust", {"errors": {}}), today=today.isoformat(),
                           look=theme.settings(db), weathers=theme.WEATHERS, weather_look=get_setting(db, "weather_look", ""))


def extras_of(db, tap) -> dict:
    """The boxes to tick when approving: what the child tapped, and the job's other extras."""
    tapped = {e["id"]: e for e in rules.tapped_extras(db, tap["id"])}
    known = {e["id"]: e for e in rules.task_extras(db, tap["task_id"])}
    extras = [{"id": e["id"], "title": e["title"], "icon": e["icon"] or "⭐", "tapped": e["id"] in tapped,
               "granted": e["id"] in tapped and tapped[e["id"]]["granted"],
               "points": tapped[e["id"]]["worth"] if e["id"] in tapped else e["points"]} for e in (tapped | known).values()]
    return {"extras": extras, "base": tap["value"] - sum(e["points"] for e in extras if e["granted"])}


def when(stamp: str, now) -> str:
    moment = rules.from_utc(stamp, now)
    return f"{day(moment.date().isoformat(), now.date())}, {board_view.label(moment)}"


def day(on: str, today: date) -> str:
    on = date.fromisoformat(on)
    names = {0: "today", 1: "yesterday", -1: "tomorrow"}
    return names.get((today - on).days, f"{on:%a} {on:%b} {on.day}")


def day_span(first: str, last: str, today: date) -> str:
    return day(first, today) if first == last else f"{day(first, today)} to {day(last, today)}"


def day_picks(today: date) -> list[dict]:
    """The usual choices for changing days. A week here runs from Monday to Sunday."""
    tomorrow, monday = today + timedelta(days=1), today + timedelta(days=7 - today.weekday())
    picks = (("Today", today, today), ("Tomorrow", tomorrow, tomorrow), ("Rest of this week", today, monday - timedelta(days=1)),
             ("Next week", monday, monday + timedelta(days=6)))
    return [{"label": label, "value": f"{first} {last}", "days": "" if first == last else f"{first:%b} {first.day} to {last:%b} {last.day}"}
            for label, first, last in picks if label != "Rest of this week" or first < last]


def is_late(db, tap, now) -> bool:
    """True when rejecting this tap will count as a miss."""
    if not tap["task_id"]:
        return False
    task = db.execute("SELECT * FROM tasks WHERE id = ?", (tap["task_id"],)).fetchone()
    if task["happens"]:
        return False
    closes = rules.closes_at(db, rules.task_rules(task), date.fromisoformat(tap["on_date"]))
    return (now - rules.GRACE).replace(tzinfo=None) >= closes


@bp.post("/approve/<int:completion_id>")
def approve(completion_id):
    extras = request.form.getlist("extras", type=int) if "with_extras" in request.form else None
    return act(partial(rules.approve, extras=extras), completion_id, undo=url_for("admin.undo_approval", completion_id=completion_id))


@bp.post("/approve/<int:completion_id>/undo")
def undo_approval(completion_id):
    db, now = current()
    try:
        paid, taken = rules.undo_approval(db, completion_id, now)
        flash("Undone. The job is waiting for you again." + (
            f" {paid - taken} of its {paid} stars were already spent, so {taken or 'none'} came off." if taken < paid else ""))
    except RuleError as error:
        flash(str(error), "error")
    return redirect(url_for("admin.index"))


@bp.post("/reject/<int:completion_id>")
def reject(completion_id):
    return act(rules.reject, completion_id)


@bp.post("/redemption/<int:redemption_id>/<any(approve, decline):choice>")
def decide_reward(redemption_id, choice):
    undo = url_for("admin.undo_reward", redemption_id=redemption_id) if choice == "approve" else None
    return act(rules.decide_reward, redemption_id, choice == "approve", undo=undo)


@bp.post("/redemption/<int:redemption_id>/undo")
def undo_reward(redemption_id):
    return act(rules.undo_reward, redemption_id, done="Undone. The stars are back and the request is waiting for you again.")


@bp.post("/miss/<int:miss_id>/forgive")
def forgive(miss_id):
    return act(rules.forgive, miss_id, done="Forgiven.")


@bp.post("/skip-day")
def add_skip_day():
    return act(rules.add_skip_day, form_date("on_date"), request.form.get("reason", "").strip()[:100])


@bp.post("/weather")
def pick_weather():
    look = request.form.get("weather", "")
    if look and look not in theme.WEATHERS:
        abort(400)
    set_setting(get_db(), "weather_look", look)
    return redirect(url_for("admin.index"), 303)


@bp.post("/skip-day/<on>/remove")
def remove_skip_day(on):
    try:
        return act(rules.remove_skip_day, date.fromisoformat(on))
    except ValueError:
        abort(404)


@bp.post("/day-change")
def add_day_change():
    db, _ = current()
    kind = request.form.get("day_type")
    if kind not in rules.DAY_TYPES:
        abort(400)
    chosen = request.form.getlist("children", type=int)
    if request.form.get("first_on") or request.form.get("last_on"):  # typed dates count before a picked button
        first = form_date("first_on" if request.form.get("first_on") else "last_on")
        last = form_date("last_on") if request.form.get("last_on") else first
    else:
        try:
            first, last = map(date.fromisoformat, request.form.get("days", "").split())
        except ValueError:
            abort(400)
    return act(rules.change_days, [k["id"] for k in board_view.children(db) if k["id"] in chosen], first, last, kind,
               done="The day is changed." if first == last else "The days are changed.")


@bp.post("/day-change/remove")
def remove_day_changes():
    return act(rules.remove_day_changes, request.form.getlist("id", type=int), done="Back to the usual week.")


@bp.route("/week", methods=["GET", "POST"])
def week():
    """The usual week: which days each child goes to school or daycare."""
    db, now = current()
    kids, errors = board_view.children(db), []
    if request.method == "POST":
        weeks = {}
        for kid in kids:
            school, daycare = ({d for d in request.form.getlist(f"{kind}-{kid['id']}", type=int) if 0 <= d <= 6}
                               for kind in ("school", "daycare"))
            if both := school & daycare:
                errors.append(f"{kid['name']}: choose school or daycare for {', '.join(forms.DAYS[d] for d in sorted(both))}.")
            weeks[kid["id"]] = {"school": school, "daycare": daycare}
        if not errors:
            rules.save_week(db, {child: {d: kind for kind, days in kinds.items() for d in days}
                                 for child, kinds in weeks.items()}, now)
            flash("Saved: the usual week")
            return redirect(url_for("admin.index", _anchor="days"))
    else:
        weeks = {kid["id"]: {"school": set(), "daycare": set()} for kid in kids}
        for row in db.execute("SELECT * FROM child_week"):
            if row["child_id"] in weeks:
                weeks[row["child_id"]][row["day_type"]].add(row["weekday"])
    return render_template("admin/week.html", kids=kids, weeks=weeks, errors=errors, icons=board_view.DAY_ICONS)


def form_date(name: str) -> date:
    try:
        return date.fromisoformat(request.form.get(name, ""))
    except ValueError:
        abort(400)


@bp.post("/adjust")
def adjust():
    """A preset button sends "stars|reason"; the free form sends its three fields.

    When something is wrong, index() shows the form again as it was sent, with each message at its field."""
    db, now = current()
    sent = {"child": request.form.get("child_id", type=int), "stars": request.form.get("stars", "").strip()[:20],
            "reason": request.form.get("reason", "").strip()[:200]}
    child = db.execute("SELECT * FROM children WHERE id = ? AND active = 1", (sent["child"],)).fetchone()
    preset = request.form.get("preset")
    if preset:
        stars, _, reason = preset.partition("|")
        reason = reason.strip()[:200]
    else:
        stars, reason = sent["stars"], sent["reason"]
    errors = {}
    if child is None:
        errors["child"] = "Choose a child first."
    try:
        amount = int(stars)
    except ValueError:
        amount = 0
    if not preset and request.form.get("sign") == "minus":
        amount = -abs(amount)
    if not amount:
        errors["stars"] = "Choose how many stars."
    elif abs(amount) > forms.MAX_STARS:
        errors["stars"] = f"That is more than {forms.MAX_STARS} stars."
    if not reason:
        errors["reason"] = "Please give a reason."
    if not errors:
        try:
            posted = rules.adjust(db, child["id"], amount, reason, now)
            flash(f"{child['name']}: {posted:+d} star{"" if abs(posted) == 1 else "s"}. {reason}")
            return redirect(url_for("admin.index"))
        except RuleError as error:
            errors["child"] = str(error)  # this child has no stars to take away
    session["adjust"] = sent | {"errors": errors}
    return redirect(url_for("admin.index", _anchor="adjust"))


# History -----------------------------------------------------------------------------

@bp.get("/ledger")
def ledger():
    db, now = current()
    kids = board_view.children(db)
    chosen = next((k for k in kids if k["id"] == request.args.get("child", type=int)), kids[0] if kids else None)
    rows = chosen and [dict(row, when=when(row["created_at"], now), undo=undo_address(row)) for row in db.execute(
        f"""SELECT l.*, {rules.NOT_UNDONE} AS stands, c.step_id FROM ledger l
           LEFT JOIN completions c ON l.ref_type = 'completion' AND c.id = l.ref_id
           WHERE l.child_id = ? ORDER BY l.id DESC LIMIT 200""", (chosen["id"],))]
    return render_template("admin/ledger.html", kids=kids, chosen=chosen, rows=rows or [],
                           balance=chosen and rules.balance(db, chosen["id"]))


def undo_address(line) -> str | None:
    """Where to undo a line of the history: stars given by hand, an approved job or an approved reward."""
    if not line["stands"]:
        return None
    if line["ref_type"] is None:
        return url_for("admin.undo", ledger_id=line["id"])
    if line["ref_type"] == "completion" and not line["step_id"]:
        return url_for("admin.undo_approval", completion_id=line["ref_id"])
    if line["ref_type"] == "redemption":
        return url_for("admin.undo_reward", redemption_id=line["ref_id"])
    return None


@bp.post("/ledger/<int:ledger_id>/undo")
def undo(ledger_id):
    db, now = current()
    try:
        rules.undo_adjustment(db, ledger_id, now)
        flash("Undone.")
    except RuleError as error:
        flash(str(error), "error")
    return redirect(url_for("admin.ledger", child=request.form.get("child", type=int)))


# Backup and restore -------------------------------------------------------------------

def data_folder() -> Path:
    return Path(current_app.config["DATABASE"]).parent


@bp.get("/backup")
def backup():
    _, now = current()
    copies = [{"name": path.name, "why": "Before a restore" if "restore" in path.name else "Before an update",
               "when": when(rules.to_utc(datetime.fromtimestamp(path.stat().st_mtime, UTC)), now)}
              for path in backups.copies(data_folder())]
    return render_template("admin/backup.html", copies=copies)


@bp.get("/backup/download")
def download_backup():
    db, now = current()
    return Response(backups.download(db), mimetype="application/vnd.sqlite3", headers={
        "Content-Disposition": f"attachment; filename=chore-board-{now:%Y-%m-%d}.db"})


@bp.post("/backup/check")
def check_backup():
    """Look at an uploaded file, or at a copy on the server, before anything is replaced."""
    request.max_content_length = backups.MAX_BYTES
    try:
        sent, name = request.files.get("file"), request.form.get("copy")
        if name:
            path = next((p for p in backups.copies(data_folder()) if p.name == name), None) or abort(404)
            with path.open("rb") as source:
                backups.check(source, data_folder())
        elif sent:
            backups.check(sent.stream, data_folder())
        else:
            raise backups.BackupError("Choose a backup file first.")
    except RequestEntityTooLarge:
        flash("That file is too big to be a backup.", "error")
    except backups.BackupError as error:
        flash(str(error), "error")
    else:
        return redirect(url_for("admin.confirm_restore"))
    return redirect(url_for("admin.backup"))


@bp.get("/backup/check")
def confirm_restore():
    db, now = current()
    file, live = backups.checked(data_folder()), backups.summary(db)
    if file is None:
        return redirect(url_for("admin.backup"))
    for board in (file, live):
        board["when"] = board["last"] and when(board["last"], now)
    return render_template("admin/restore.html", file=file, live=live)


@bp.post("/backup/cancel")
def cancel_restore():
    backups.forget(data_folder())
    return redirect(url_for("admin.backup"))


@bp.post("/backup/restore")
def restore_backup():
    db, now = current()
    try:
        backups.restore(db, data_folder(), request.form.get("mark", ""), now)
    except backups.BackupError as error:
        flash(str(error), "error")
    else:
        prepare_data(current_app._get_current_object())
        flash("The backup is on the board. The board as it was before is under Copies on the server.")
    return redirect(url_for("admin.backup"))


# Children ----------------------------------------------------------------------------

PART_TITLES = {"skin": "Skin", "hair": "Hair", "haircolor": "Hair color", "mouth": "Mouth", "freckles": "Freckles",
               "glasses": "Glasses", "clothes": "Clothes", "extra": "On the head", "size": "Size on the board"}


@bp.get("/children")
def children():
    db = get_db()
    return render_template("admin/children.html", kids=board_view.children(db), hidden=family.hidden_children(db))


def child_name() -> str:
    return request.form.get("name", "").strip()[:30]


@bp.post("/children")
def add_child():
    if not child_name():
        flash("Write the child's name.", "error")
        return redirect(url_for("admin.children"), 303)
    child_id = family.add_child(get_db(), child_name())
    flash(f"{child_name()} is on the board. Now make their figure, or do that later.")
    return redirect(url_for("admin.edit_child", child_id=child_id), 303)


@bp.post("/children/<int:child_id>/<any(up, down):way>")
def move_child(child_id, way):
    family.move(get_db(), "children", child_id, -1 if way == "up" else 1)
    return redirect(url_for("admin.children"), 303)


@bp.post("/children/<int:child_id>/<any(hide, show):choice>")
def show_child(child_id, choice):
    db, now = current()
    child = db.execute("SELECT * FROM children WHERE id = ?", (child_id,)).fetchone() or abort(404)
    if family.show_child(db, child_id, choice == "show", now):
        flash(f"{child['name']} is back on the board." if choice == "show" else
              f"{child['name']} is off the board. Their stars and history are kept.")
    return redirect(url_for("admin.children"), 303)


@bp.route("/children/<int:child_id>", methods=["GET", "POST"])
def edit_child(child_id):
    """The name and the figure maker. Choices in the address are tried out; posting them saves them."""
    db = get_db()
    child = db.execute("SELECT * FROM children WHERE id = ? AND active = 1", (child_id,)).fetchone() or abort(404)
    sent = request.values
    parts = avatar.clean(sent if "skin" in sent else avatar.of(child) or {})
    color = sent.get("color") if sent.get("color") in avatar.COLORS else child["color"]
    if request.method == "POST":
        name = child_name() or child["name"]
        db.execute("UPDATE children SET name = ?, avatar = ?, color = ? WHERE id = ?", (name, json.dumps(parts), color, child_id))
        flash(f"Saved: {name}")
        return redirect(url_for("admin.children"), 303)
    groups = [{"title": "Favorite color, also for the clothes", "name": "color", "chosen": color, "options": [
        {"value": c, "label": c, "whole": True, "url": avatar.address("everyday", c, parts)} for c in avatar.COLORS]}]
    for part, title in PART_TITLES.items():
        whole = part in ("clothes", "size")
        groups.append({"title": title, "name": part, "chosen": parts[part], "options": [
            {"value": value, "label": label, "whole": whole,
             "url": avatar.address("everyday" if whole else "face", color, parts | {part: value})}
            for value, label in avatar.PARTS[part].items()]})
    return render_template("admin/_child_parts.html" if "HX-Request" in request.headers else "admin/child_form.html",
                           child=child, parts=parts, color=color, groups=groups, address=avatar.address)


# Jobs --------------------------------------------------------------------------------

@bp.get("/tasks")
def tasks():
    db, now = current()
    rows = db.execute(
        """SELECT t.*, k.name, k.color, k.avatar, (SELECT group_concat(weekday) FROM task_days d WHERE d.task_id = t.id) AS days
           FROM tasks t JOIN children k ON k.id = t.child_id AND k.active = 1
           WHERE t.kind = 'chore' OR (t.kind = 'oneoff' AND t.due_date >= ? AND t.saved_job_id IS NULL)
           ORDER BY t.active DESC, k.sort, t.sort, t.id""",
        ((now.date() - timedelta(days=14)).isoformat(),)).fetchall()
    return render_template("admin/tasks.html", tasks=[dict(r, options=rules.task_options(db, r["id"]), extras=rules.task_extras(db, r["id"]), schedule=schedule(r, now.date()), **{"from": time_label(r["from_time"])}, due=time_label(r["due_time"]),
                                       quick=time_label(r["quick_until"])) for r in rows])


def time_label(text: str | None) -> str | None:
    return board_view.label(dt.time.fromisoformat(text)) if text else None


def schedule(row, today) -> str:
    if "kind" in row.keys() and row["kind"] == "oneoff":
        return day(row["due_date"], today)
    return forms.schedule_names(row["days"], row["day_types"])


def copy_of(db, table: str):
    """The job or routine named in ?copy=, whose form is the start for a new one."""
    return db.execute(f"SELECT * FROM {table} WHERE id = ?", (request.args.get("copy", type=int),)).fetchone()


@bp.route("/tasks/new", methods=["GET", "POST"])
def new_task():
    db, now = current()
    source = copy_of(db, "tasks")
    form = forms.TaskForm.load(db, source) if source else forms.TaskForm.blank(now.date())
    if request.method == "POST":
        form = forms.TaskForm.read(request.form)
        if not form.errors:
            form.create(db, now)
            flash(f"Added: {form.values['title']}")
            return redirect(url_for("admin.tasks"))
    return render_template("admin/task_form.html", form=form, task=None, kids=board_view.children(db))


@bp.route("/tasks/<int:task_id>", methods=["GET", "POST"])
def edit_task(task_id):
    db, now = current()
    task = db.execute("SELECT t.*, k.name FROM tasks t JOIN children k ON k.id = t.child_id WHERE t.id = ?",
                      (task_id,)).fetchone() or abort(404)
    form = forms.TaskForm.load(db, task)
    if request.method == "POST":
        form = forms.TaskForm.read(request.form, task)
        if not form.errors:
            form.update(db, task, now)
            flash(f"Saved: {form.values['title']}")
            return redirect(url_for("admin.tasks"))
    return render_template("admin/task_form.html", form=form, task=task, kids=[])


# Saved jobs, put on the board when they are needed ----------------------------------------

def put_up_parts(db, now) -> dict:
    """What admin/_put_up.html shows."""
    return {"saved_jobs": saved.jobs(db), "put_up_kids": board_view.children(db),
            "up_now": [dict(t, until=board_view.label(t["ends"]) if t["ends"].date() == now.date() else None)
                       for t in saved.on_board(db, now)]}


def back_from_put_up():
    """To the page the button was on."""
    return redirect(url_for("admin.saved_list") if request.args.get("from") == "list" else url_for("admin.index"))


@bp.get("/tasks/saved")
def saved_list():
    db, now = current()
    return render_template("admin/saved.html", **put_up_parts(db, now), jobs=db.execute(
        "SELECT s.*, b.name AS badge FROM saved_jobs s LEFT JOIN badges b ON b.category = s.category "
        "ORDER BY s.active DESC, s.id").fetchall())


@bp.route("/tasks/saved/new", methods=["GET", "POST"], defaults={"job_id": None})
@bp.route("/tasks/saved/<int:job_id>", methods=["GET", "POST"])
def edit_saved(job_id):
    db, _ = current()
    job = job_id and (db.execute("SELECT * FROM saved_jobs WHERE id = ?", (job_id,)).fetchone() or abort(404))
    form = forms.SavedJobForm.load(job) if job else forms.SavedJobForm.blank()
    if request.method == "POST":
        form = forms.SavedJobForm.read(request.form, job_id is None)
        if not form.errors:
            form.save(db, job_id)
            flash(f"Saved: {form.values['title']}")
            return redirect(url_for("admin.saved_list"))
    return render_template("admin/saved_form.html", form=form, job=job, badges=db.execute("SELECT * FROM badges ORDER BY id").fetchall())


@bp.post("/tasks/saved/put-up")
def put_up():
    db, now = current()
    try:
        text, added = saved.put_up(db, request.form.get("job", 0, int), request.form.getlist("children", type=int), now)
        flash({"text": text, "undo": url_for("admin.take_off", task=added, **{"from": request.args.get("from")})}, "undo")
    except RuleError as error:
        flash(str(error), "error")
    return back_from_put_up()


@bp.post("/tasks/saved/take-off")
def take_off():
    db, now = current()
    try:
        saved.take_off(db, request.args.getlist("task", type=int), now)
        flash("It is off the board.")
    except RuleError as error:
        flash(str(error), "error")
    return back_from_put_up()


# Quests and their badges -----------------------------------------------------------------

@bp.get("/tasks/quests")
def quest_list():
    db, now = current()
    rows = [dict(r, over=bool(r["expires_at"]) and rules.from_utc(r["expires_at"], now) <= now,
                 last=r["expires_at"] and day(forms.last_day(r["expires_at"], now).isoformat(), now.date()),
                 today=str(quests.moment(now)["weekday"]) in (r["days"] or "").split(","),
                 days=r["days"] and forms.day_names(r["days"]),
                 **{name: r[column] and board_view.label(dt.time.fromisoformat(r[column])) for name, column in (("from", "from_time"), ("due", "due_time"))})
            for r in db.execute(
        f"""SELECT t.*, b.name AS badge,
                  (SELECT group_concat(d.weekday) FROM task_days d WHERE d.task_id = t.id) AS days,
                  (SELECT group_concat(name || ' ' || times, ', ')
                   FROM (SELECT k.name, COUNT(*) AS times FROM completions c JOIN quest_claims q ON q.id = c.claim_id
                         JOIN children k ON k.id = c.child_id WHERE q.quest_id = t.id AND c.status = 'approved' AND q.on_date > :week_ago
                         GROUP BY k.id ORDER BY k.sort, k.id)) AS week,
                  (SELECT group_concat(k.name || CASE c.status WHEN 'approved' THEN ' did it' WHEN 'pending' THEN ' waits for you'
                                       ELSE ' took it' END, ', ')
                   FROM quest_claims q JOIN children k ON k.id = q.child_id
                   LEFT JOIN completions c ON c.claim_id = q.id AND c.status <> 'rejected'
                   WHERE q.quest_id = t.id AND q.on_date IS {quests.DAY} AND q.released_at IS NULL) AS who
           FROM tasks t LEFT JOIN badges b ON b.category = t.category
           WHERE t.kind = 'quest' AND t.saved_job_id IS NULL ORDER BY t.active DESC, t.id DESC LIMIT 100""",
        quests.moment(now) | {"week_ago": (now.date() - timedelta(days=7)).isoformat()})]
    return render_template("admin/quests.html", quests=rows)


@bp.route("/tasks/quests/new", methods=["GET", "POST"], defaults={"quest_id": None})
@bp.route("/tasks/quests/<int:quest_id>", methods=["GET", "POST"])
def edit_quest(quest_id):
    db, now = current()
    quest = copy_of(db, "tasks") if quest_id is None else (
        db.execute("SELECT * FROM tasks WHERE id = ? AND kind = 'quest'", (quest_id,)).fetchone() or abort(404))
    if request.method == "POST":
        form = forms.QuestForm.read(request.form, now, quest_id is None)
        if not form.errors:
            form.save(db, quest_id, now)
            flash(f"Saved: {form.values['title']}")
            return redirect(url_for("admin.quest_list"))
    else:
        form = forms.QuestForm.load(db, quest, now) if quest and quest["kind"] == "quest" else forms.QuestForm.blank()
        if quest_id is None:
            form.values.update(last_day=None, active=1)
    return render_template("admin/quest_form.html", form=form, quest=quest if quest_id else None,
                           badges=db.execute("SELECT * FROM badges ORDER BY id").fetchall())


@bp.route("/tasks/badges", methods=["GET", "POST"])
def badges():
    db, _ = current()
    form = forms.BadgeForm.load(db)
    if request.method == "POST":
        form = forms.BadgeForm.read(request.form)
        if not form.errors:
            form.save(db)
            flash("Saved.")
            return redirect(url_for("admin.quest_list"))
    return render_template("admin/badges.html", form=form)


# Heroes ----------------------------------------------------------------------------------

@bp.route("/tasks/heroes", methods=["GET", "POST"])
def heroes():
    """Posting saves the perks. Good days and rest days have their own forms."""
    db, now = current()
    today = now.date()
    form = forms.PerkForm.load(db)
    if request.method == "POST":
        form = forms.PerkForm.read(request.form)
        if not form.errors:
            form.save(db)
            flash("Saved.")
            return redirect(url_for("admin.heroes"))
    kids = [dict(k, level=hero.level_at(hero.stars_earned(db, k["id"])), hearts=hero.hearts(db, k["id"], today))
            for k in board_view.children(db)]
    rests = [dict(r, days=day_span(r["first_on"], r["last_on"], today)) for r in db.execute(
        "SELECT r.*, k.name FROM hero_rests r JOIN children k ON k.id = r.child_id AND k.active = 1 "
        "WHERE r.last_on >= ? ORDER BY r.first_on, r.id", ((today - timedelta(days=7)).isoformat(),))]
    return render_template("admin/heroes.html", form=form, kids=kids, rests=rests, today=today.isoformat(), all_hearts=hero.HEARTS)


@bp.post("/tasks/heroes/good-day")
def good_day():
    """A new number counts from today, so past days stay as they were."""
    db, now = current()
    form = forms.Form({})
    with write(db):
        for kid in board_view.children(db):
            stars = form.stars(request.form.get(f"stars_{kid['id']}"), f"{kid['name']}'s number")
            if not form.errors and stars != hero.target(db, kid["id"], now.date()):
                db.execute("INSERT INTO hero_targets (child_id, from_on, stars) VALUES (?, ?, ?) ON CONFLICT DO UPDATE SET stars = excluded.stars",
                           (kid["id"], now.date().isoformat(), stars))
    flash(form.errors[0], "error") if form.errors else flash("Saved.")
    return redirect(url_for("admin.heroes"))


@bp.post("/tasks/heroes/rest")
def add_hero_rest():
    db, _ = current()
    first = form_date("first_on")
    last = form_date("last_on") if request.form.get("last_on") else first
    chosen = [k["id"] for k in board_view.children(db) if k["id"] in request.form.getlist("children", type=int)]
    if not chosen or last < first:
        flash("Choose at least one child." if not chosen else "The last day is before the first day.", "error")
    else:
        db.executemany("INSERT INTO hero_rests (child_id, first_on, last_on) VALUES (?, ?, ?)",
                       [(child, first.isoformat(), last.isoformat()) for child in chosen])
        flash("Saved.")
    return redirect(url_for("admin.heroes"))


@bp.post("/tasks/heroes/rest/<int:rest_id>/remove")
def remove_hero_rest(rest_id):
    current()[0].execute("DELETE FROM hero_rests WHERE id = ?", (rest_id,))
    return redirect(url_for("admin.heroes"))


@bp.post("/perk/<int:perk_id>/<int:child_id>/given")
def give_perk(perk_id, child_id):
    return act(hero.give_perk, perk_id, child_id, undo=lambda given: url_for("admin.undo_perk", use_id=given["use"]))


@bp.post("/perk/<int:perk_id>/<int:child_id>/not-now")
def decline_perk(perk_id, child_id):
    return act(hero.drop_pick, perk_id, child_id)


@bp.post("/perk/given/<int:use_id>/undo")
def undo_perk(use_id):
    return act(hero.undo_perk, use_id, done="Undone. The treat is waiting for you again.")


# Routines ------------------------------------------------------------------------------

@bp.get("/routines")
def routines():
    db, _ = current()
    rows = db.execute(
        """SELECT r.*, (SELECT group_concat(weekday) FROM routine_days d WHERE d.routine_id = r.id) AS days,
                  (SELECT COUNT(*) FROM routine_steps s WHERE s.routine_id = r.id AND s.active = 1) AS step_count,
                  (SELECT group_concat(name, ', ') FROM (SELECT k.name FROM routine_children rc
                     JOIN children k ON k.id = rc.child_id AND k.active = 1
                     WHERE rc.routine_id = r.id ORDER BY k.sort)) AS names
           FROM routines r ORDER BY r.active DESC, r.sort, r.id""").fetchall()
    return render_template("admin/routines.html",
                           routines=[dict(r, **{"from": time_label(r["from_time"])}, schedule=schedule(r, None),
                                          quick=time_label(r["quick_until"])) for r in rows])


@bp.route("/routines/new", methods=["GET", "POST"], defaults={"routine_id": None})
@bp.route("/routines/<int:routine_id>", methods=["GET", "POST"])
def edit_routine(routine_id):
    db, _ = current()
    if routine_id is None:
        source = copy_of(db, "routines")
        form = forms.RoutineForm.load(db, source) if source else forms.RoutineForm.blank()
        for step in form.values["steps"]:
            step["id"] = ""  # the copy gets its own steps
    else:
        routine = db.execute("SELECT * FROM routines WHERE id = ?", (routine_id,)).fetchone() or abort(404)
        form = forms.RoutineForm.load(db, routine)
    if request.method == "POST":
        form = forms.RoutineForm.read(request.form)
        if not form.errors:
            form.save(db, routine_id)
            flash(f"Saved: {form.values['title']}")
            return redirect(url_for("admin.routines"))
    return render_template("admin/routine_form.html", form=form, routine_id=routine_id,
                           kids=board_view.children(db))
