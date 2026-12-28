"""More parent pages: the rewards and the family goals, the settings, and the first setup."""

from zoneinfo import ZoneInfo, available_timezones

from flask import abort, current_app, flash, redirect, render_template, request, url_for

from ..db import get_db, get_setting
from ..services import avatar, family, forms, rules, theme, weather
from ..setup_file import WEEKDAYS
from . import current
from .admin import bp, day_span


# Rewards and goals -------------------------------------------------------------------

def open_goals(db, today) -> list:
    """The goals that can still be changed: running, to come, or switched off but able to return."""
    return db.execute("SELECT * FROM family_goals WHERE ends_on >= ? OR repeats_weekly = 1 "
                      "ORDER BY active DESC, ends_on, id", (today.isoformat(),)).fetchall()


@bp.get("/rewards")
def rewards():
    db, now = current()
    goals = [dict(g, tiers=rules.goal_tiers(g), earned=rules.goal_progress(db, g),
                  when="every week" if g["repeats_weekly"] else day_span(g["starts_on"], g["ends_on"], now.date()))
             for g in open_goals(db, now.date())]
    return render_template("admin/rewards.html", goals=goals, rewards=db.execute(
        "SELECT * FROM rewards ORDER BY active DESC, sort, id").fetchall())


@bp.route("/rewards/new", methods=["GET", "POST"], defaults={"reward_id": None})
@bp.route("/rewards/<int:reward_id>", methods=["GET", "POST"])
def edit_reward(reward_id):
    db = get_db()
    reward = None
    if reward_id is not None:
        reward = db.execute("SELECT * FROM rewards WHERE id = ?", (reward_id,)).fetchone() or abort(404)
    form = forms.RewardForm.load(reward) if reward else forms.RewardForm.blank()
    if request.method == "POST":
        form = forms.RewardForm.read(db, request.form, reward)
        if not form.errors:
            form.save(db, reward_id)
            flash(f"Saved: {form.values['title']}")
            return redirect(url_for("admin.rewards"), 303)
    return render_template("admin/reward_form.html", form=form, reward=reward)


@bp.post("/rewards/<int:reward_id>/<any(up, down):way>")
def move_reward(reward_id, way):
    family.move(get_db(), "rewards", reward_id, -1 if way == "up" else 1)
    return redirect(url_for("admin.rewards"), 303)


@bp.route("/goals/new", methods=["GET", "POST"], defaults={"goal_id": None})
@bp.route("/goals/<int:goal_id>", methods=["GET", "POST"])
def edit_goal(goal_id):
    db, now = current()
    goal = None
    if goal_id is not None:
        goal = next((g for g in open_goals(db, now.date()) if g["id"] == goal_id), None) or abort(404)
    form = forms.GoalForm.load(goal) if goal else forms.GoalForm.blank(now.date())
    if request.method == "POST":
        form = forms.GoalForm.read(request.form, now.date(), goal)
        if not form.errors:
            form.save(db, goal_id, now)
            flash(f"Saved: {form.values['title']}")
            return redirect(url_for("admin.rewards", _anchor="goals"), 303)
    return render_template("admin/goal_form.html", form=form, goal=goal)


# Settings and the first setup ----------------------------------------------------------

def use_zone(name: str):
    """From the next request on, the app lives in this time zone. Returns the time there."""
    current_app.config["ZONE"] = ZoneInfo(name)
    return current_app.config["UTCNOW"]().astimezone(current_app.config["ZONE"])


@bp.route("/settings", methods=["GET", "POST"])
def settings():
    db, _ = current()
    form = forms.SettingsForm.load(db)
    if request.method == "POST":
        before, form = form.values["look"], forms.SettingsForm.read(request.form)
        if not form.errors:
            family.save_settings(db, form.values, use_zone(form.values["timezone"]))
            if any(before[key] != form.values["look"][key] for key in ("latitude", "longitude")):
                weather.forget()
            flash("Saved: settings")
            return redirect(url_for("admin.index"), 303)
    return render_template("admin/settings.html", form=form, weekdays=WEEKDAYS, seasons=theme.SEASONS,
                           zones=sorted(available_timezones()))


@bp.route("/start", methods=["GET", "POST"])
def start():
    """After the first PIN, when there was no setup.toml."""
    db = get_db()
    if family.is_set_up(db):
        return redirect(url_for("admin.index"))
    form = forms.StartForm.blank()
    if request.method == "POST":
        form = forms.StartForm.read(request.form)
        if not form.errors:
            family.start(db, form.values["family_name"], form.values["timezone"], form.children)
            use_zone(get_setting(db, "timezone"))
            return redirect(url_for("admin.index"), 303)
    return render_template("admin/start.html", form=form, colors=avatar.COLORS, zones=sorted(available_timezones()))
