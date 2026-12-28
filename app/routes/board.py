"""The board. No login: children tap their own tiles.

With HTMX each route returns just the part that changed. Without it, the same links and forms
work as ordinary pages.
"""

import hashlib
from datetime import date

from flask import Blueprint, Response, abort, current_app, make_response, redirect, render_template, request

from ..services import avatar as figures
from ..services import board_view, hero, quests, rules, theme
from . import current

bp = Blueprint("board", __name__)


def is_htmx() -> bool:
    return "HX-Request" in request.headers


def page_date() -> date:
    """The day the tapped page was drawn for."""
    try:
        return date.fromisoformat(request.form.get("on", ""))
    except ValueError:
        abort(400)


def live(db, now, seen=None, just=None) -> tuple[str, str]:
    """The #live block and a hash of what it shows. For seen and just, see board_view.celebrate."""
    view, look = board_view.board(db, now), theme.body_classes(db, now.date())
    board_view.celebrate(db, view, seen, just)
    inner = render_template("_live.html", friends=figures.in_scene(view["kids"], look),
                            faces=figures.over_title(view["kids"]), **view)
    version = hashlib.sha256(inner.encode()).hexdigest()[:16]
    leaving = [t["leaves"] for k in view["kids"] for t in k["shown"] if t["leaves"]]
    return render_template("_live_wrap.html", inner=inner, version=version, look=look, seen=rules.last_line(db),
                           next_leaves=min(leaving, default=None)), version


def full_page(db, now, sheet=None):
    block, _ = live(db, now)
    return render_template("board.html", live=block, sheet=sheet, look=theme.body_classes(db, now.date()),
                           family_name=board_view.get_setting(db, "family_name", "Our family"))


def board_or_home(db, now, anchor="", close_sheet=False, just=None):
    if not is_htmx():
        return redirect(f"/{anchor}", 303)
    block, _ = live(db, now, just=just)
    return block + ('<div id="sheet" hx-swap-oob="innerHTML"></div>' if close_sheet else "")


def sheet_or_page(db, now, sheet):
    if not is_htmx():
        return full_page(db, now, sheet)
    # A sheet moves when a child opens it, and not when it comes back after a tap inside it.
    return render_template("_sheet.html", sheet=dict(sheet, opening=request.method == "GET" and "back" not in request.args))


@bp.get("/")
def home():
    return full_page(*current())


@bp.get("/board/live")
def refresh():
    db, now = current()
    if (request.args.get("build") != current_app.config["BUILD"]
            or request.args.get("look") != theme.body_classes(db, now.date())):
        response = make_response("", 204)
        response.headers["HX-Refresh"] = "true"  # the app was updated or the look changed: load the whole page again
        return response
    block, version = live(db, now, request.args.get("seen", type=int))
    return ("", 204) if request.args.get("v") == version else block


@bp.get("/avatar/<any(face, everyday, warm, rain):view>/<spec>.svg")
def avatar(view, spec):
    """One drawing. Everything it shows is in its address, so nothing is looked up."""
    parts = figures.read_spec(spec) or abort(404)
    skin, blush = figures.SKINS[parts["skin"]]
    return Response(render_template("avatar.svg", a=parts, view=view, skin=skin, blush=blush), mimetype="image/svg+xml")


@bp.get("/avatar/hero-<theme>-<int:worn>-<int:world>/<spec>.svg")
def hero_picture(theme, worn, world, spec):
    """A child as a hero, with the first pieces of gear, pets and places. All in the address, as above."""
    parts = figures.read_spec(spec)
    if not parts or theme not in hero.THEMES:
        abort(404)
    gear, places = hero.pieces_of(theme)
    if worn > len(gear) or world > len(places):
        abort(404)
    skin, blush = figures.SKINS[parts["skin"]]
    return Response(render_template("avatar.svg", a=parts, view="hero", skin=skin, blush=blush, theme=theme,
                                    worn=[key for _, key in gear[:worn] + places[:world]]), mimetype="image/svg+xml")


@bp.get("/hero/<int:child_id>")
def hero_page(child_id):
    db, now = current()
    child = next((c for c in board_view.children(db) if c["id"] == child_id), None) or abort(404)
    return sheet_or_page(db, now, {"kind": "hero", "kid": child, "hero": hero.page(db, child, now)})


@bp.get("/sheet/close")
def close_sheet():
    return "" if is_htmx() else redirect("/", 303)


@bp.post("/tap/task/<int:task_id>")
def tap_task(task_id):
    db, now = current()
    option_id, tapped = request.form.get("option", type=int), None
    try:
        tapped = rules.tap_task(db, task_id, page_date(), now, option_id)
    except rules.RuleError:
        pass  # the board that comes back shows how things stand
    if rules.task_extras(db, task_id):
        return choices_again(db, now, task_id, tapped and "job")
    return board_or_home(db, now, close_sheet=option_id is not None, just=tapped and ("tap", tapped))


@bp.post("/tap/extra/<int:task_id>/<int:extra_id>/<any(add, remove):change>")
def tap_extra(task_id, extra_id, change):
    db, now = current()
    try:
        rules.tap_extra(db, task_id, extra_id, change == "add", page_date(), now)
    except rules.RuleError:
        pass
    return choices_again(db, now, task_id, extra_id if change == "add" else None)


def choices_again(db, now, task_id, just=None):
    """The sheet stays open while there are extras to add."""
    if not is_htmx():
        return redirect(f"/job/{task_id}", 303)
    sheet = choices_sheet(db, now, task_id)
    response = make_response(render_template("_sheet.html", sheet=dict(sheet, just=just)) if sheet else "")
    response.headers["HX-Trigger"] = "board-changed"
    return response


@bp.get("/job/<int:task_id>")
def choices(task_id):
    """The choices and extras of a job, for as long as the child can tap one."""
    db, now = current()
    return sheet_or_page(db, now, choices_sheet(db, now, task_id) or abort(404))


def choices_sheet(db, now, task_id):
    kid, tile = next(((k, t) for k in board_view.kids(db, now) for t in k["tiles"]
                      if not t["routine"] and t["id"] == task_id and t["pick"]), (None, None))
    return tile and {"kind": "choices", "kid": kid, "job": tile, "on": now.date().isoformat()}


@bp.get("/finished/<int:child_id>")
def finished(child_id):
    """What has faded from the board today: done, missed or closed."""
    db, now = current()
    kid = next((k for k in board_view.kids(db, now) if k["id"] == child_id and k["past"]), None) or abort(404)
    return sheet_or_page(db, now, {"kind": "finished", "kid": kid})


def routine_sheet(db, now, routine_id, child_id):
    kid = next((k for k in board_view.kids(db, now) if k["id"] == child_id), None)
    routine = kid and next((t for t in kid["tiles"] if t["routine"] and t["id"] == routine_id), None)
    return routine and {"kind": "routine", "kid": kid, "routine": routine, "on": now.date().isoformat()}


@bp.get("/routine/<int:routine_id>/<int:child_id>")
def routine(routine_id, child_id):
    db, now = current()
    return sheet_or_page(db, now, routine_sheet(db, now, routine_id, child_id) or abort(404))


@bp.post("/tap/step/<int:step_id>/<int:child_id>")
def tap_step(step_id, child_id):
    db, now = current()
    step = db.execute("SELECT routine_id FROM routine_steps WHERE id = ?", (step_id,)).fetchone() or abort(404)
    just = None
    try:
        rules.tap_step(db, step_id, child_id, page_date(), now)
        just = step_id
    except rules.RuleError:
        pass
    if not is_htmx():
        return redirect(f"/routine/{step['routine_id']}/{child_id}", 303)
    sheet = routine_sheet(db, now, step["routine_id"], child_id)
    response = make_response(render_template("_sheet.html", sheet=dict(sheet, just=just)) if sheet else "")
    response.headers["HX-Trigger"] = "board-changed"
    return response


@bp.post("/hero/<int:child_id>/theme")
def hero_theme(child_id):
    db, _ = current()
    try:
        hero.pick_theme(db, child_id, request.form.get("theme"))
    except rules.RuleError:
        pass
    return hero_page(child_id) if is_htmx() else redirect(f"/hero/{child_id}", 303)


@bp.post("/hero/<int:child_id>/perk/<int:perk_id>/<any(pick, back):choice>")
def hero_perk(child_id, perk_id, choice):
    db, now = current()
    try:
        (hero.pick_perk if choice == "pick" else hero.drop_pick)(db, perk_id, child_id, now)
    except rules.RuleError:
        pass  # the page that comes back shows how things stand
    return hero_page(child_id) if is_htmx() else redirect(f"/hero/{child_id}", 303)


@bp.get("/quest/<int:quest_id>/who")
def quest(quest_id):
    db, now = current()
    return sheet_or_page(db, now, {"kind": "quest", "quest": quests.open_quest(db, quest_id, now) or abort(404), "kid": None})


@bp.post("/quest/<int:quest_id>/take")
def take_quest(quest_id):
    return change_quest(quests.take, quest_id, request.form.get("child_id", type=int))


@bp.get("/claim/<int:claim_id>")
def claim(claim_id):
    """A quest the child has: done, or back on the board."""
    db, now = current()
    kid, tile = next(((k, t) for k in board_view.kids(db, now) for t in k["tiles"]
                      if t.get("quest") and t["id"] == claim_id and t["state"] == "open"), (None, None))
    return sheet_or_page(db, now, {"kind": "quest", "quest": tile, "kid": kid} if tile else abort(404))


@bp.post("/claim/<int:claim_id>/<any(done, back):choice>")
def finish_quest(claim_id, choice):
    return change_quest(quests.finish if choice == "done" else quests.put_back, claim_id)


def change_quest(action, *args):
    db, now = current()
    result = None
    try:
        result = action(db, *args, now)
    except rules.RuleError:
        pass
    just = result and ("claim" if action is quests.take else "tap", result)
    return board_or_home(db, now, "#quests", close_sheet=True, just=just)


@bp.post("/tap/<int:completion_id>/back")
def take_back(completion_id):
    """The second tap on a job that waits for a parent."""
    db, now = current()
    try:
        rules.take_back_tap(db, completion_id, now)
    except rules.RuleError:
        pass  # a parent was quicker, or it was a double tap: the board shows how it is
    return board_or_home(db, now, close_sheet=True)


@bp.get("/goal/<int:goal_id>")
def goal(goal_id):
    """Who put how many stars into a family goal."""
    db, now = current()
    return sheet_or_page(db, now, {"kind": "goal", "goal": board_view.goal_jar(db, goal_id, now) or abort(404)})


def prizes_sheet(db, child_id):
    child = next((c for c in board_view.children(db) if c["id"] == child_id), None) or abort(404)
    return {"kind": "prizes", "kid": child, "has": rules.available(db, child_id), "rewards": board_view.rewards(db)}


@bp.get("/prizes/<int:child_id>")
def prizes(child_id):
    db, now = current()
    return sheet_or_page(db, now, prizes_sheet(db, child_id))


@bp.get("/prizes/<int:child_id>/<int:reward_id>")
def reward(child_id, reward_id):
    db, now = current()
    sheet = prizes_sheet(db, child_id)
    row = next((r for r in sheet["rewards"] if r["id"] == reward_id), None) or abort(404)
    return sheet_or_page(db, now, dict(sheet, kind="reward", reward=row))


@bp.post("/reward/<int:reward_id>/request")
def request_reward(reward_id):
    db, now = current()
    back = "back" in request.form
    child_id, just = request.form.get("back" if back else "child_id", type=int), None
    try:
        (rules.take_back_request if back else rules.request_reward)(db, reward_id, child_id, now)
        just = None if back else reward_id
    except rules.RuleError:
        pass
    if not is_htmx():
        return redirect(f"/prizes/{child_id}", 303)
    # Back to the prizes, where this one now waits for a grown-up.
    sheet = render_template("_sheet.html", sheet=dict(prizes_sheet(db, child_id), just=just))
    return board_or_home(db, now) + f'<div id="sheet" hx-swap-oob="innerHTML">{sheet}</div>'
