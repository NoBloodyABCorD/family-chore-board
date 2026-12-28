"""Star rules against a real database. "Example N" is a worked example from the specification."""

from datetime import date, timedelta

import pytest
from conftest import DAY, at

from app.services import board_view, rules
from app.services.rules import RuleError

ROOM = dict(title="Clean your room", points=10, quick_bonus=5, quick_until="18:00", due_time="20:00")
ART = dict(title="Tidy the art table", points=4, due_time="16:00", miss_penalty=3)


def tile(house, task_id, now):
    return next(t for k in board_view.kids(house.db, now) for t in k["tiles"] if not t["routine"] and t["id"] == task_id)


# Quick bonus and approval

def test_example_1_quick_bonus_is_locked_at_the_tap(house):
    room = house.task(1, **ROOM)
    shown = tile(house, room, at(17, 41))
    assert (shown["value"], shown["later_value"], shown["quick_until"]) == (15, 10, "6:00")
    tap = rules.tap_task(house.db, room, DAY, at(17, 42))
    assert (tile(house, room, at(18, 20))["state"], house.balance(1)) == ("pending", 0)
    rules.approve(house.db, tap, at(18, 30))
    assert (tile(house, room, at(18, 31))["state"], house.balance(1)) == ("done", 15)


def test_example_1_late_tap_gets_the_normal_value(house):
    room = house.task(1, **ROOM)
    tap = rules.tap_task(house.db, room, DAY, at(18, 5))
    assert house.scalar("SELECT value FROM completions WHERE id = ?", tap) == 10


def test_the_board_drops_on_time_and_a_tap_gets_a_minute_of_grace(house):
    room, other = house.task(1, **ROOM), house.task(2, **ROOM)
    assert tile(house, room, at(18))["value"] == 10
    rules.tap_task(house.db, room, DAY, at(18, second=59))
    rules.tap_task(house.db, other, DAY, at(18, 1))
    assert [r[0] for r in house.db.execute("SELECT value FROM completions ORDER BY id")] == [15, 10]


def test_a_rejected_tap_reopens_at_the_value_of_the_moment(house):
    room = house.task(1, **ROOM)
    rules.reject(house.db, rules.tap_task(house.db, room, DAY, at(17, 42)), at(18, 10))
    shown = tile(house, room, at(18, 11))
    assert (shown["state"], shown["value"], house.balance(1)) == ("open", 10, 0)
    rules.tap_task(house.db, room, DAY, at(18, 15))


def test_nothing_counts_twice(house):
    room = house.task(1, **ROOM)
    tap = rules.tap_task(house.db, room, DAY, at(17))
    with pytest.raises(RuleError):
        rules.tap_task(house.db, room, DAY, at(17, 1))
    rules.approve(house.db, tap, at(17, 2))
    for decide in (rules.approve, rules.reject):
        with pytest.raises(RuleError):
            decide(house.db, tap, at(17, 3))
    assert house.balance(1) == 15


def test_a_job_without_approval_pays_at_the_tap(house):
    rules.tap_task(house.db, house.task(1, 2, requires_approval=0), DAY, at(8))
    assert house.balance(1) == 2


def test_a_choice_sets_the_stars_and_counts_once(house):
    meal, everything, some = house.meal()
    shown = tile(house, meal, at(17))
    assert (shown["pick"], shown["value"], [c["value"] for c in shown["choices"]]) == (True, 5, [5, 2])
    other_job, other_choice, _ = house.meal()
    for wrong in (None, other_choice):
        with pytest.raises(RuleError, match="Pick one"):
            rules.tap_task(house.db, meal, DAY, at(17), wrong)
    with pytest.raises(RuleError, match="Pick one"):
        rules.tap_task(house.db, house.task(1), DAY, at(17), some)
    rules.approve(house.db, rules.tap_task(house.db, meal, DAY, at(17), some), at(18))
    assert (house.balance(1), tile(house, meal, at(18))["choice"]) == (2, "Ate some")
    with pytest.raises(RuleError, match="Already"):
        rules.tap_task(house.db, meal, DAY, at(18), everything)
    assert house.balance(1) == 2


def test_another_choice_replaces_the_one_that_waits(house):
    meal, everything, some = house.meal(due_time="19:00", miss_penalty=3)
    first = rules.tap_task(house.db, meal, DAY, at(18), some)
    with pytest.raises(RuleError, match="Already"):
        rules.tap_task(house.db, meal, DAY, at(18), some)
    second = rules.tap_task(house.db, meal, DAY, at(18, 20), everything)
    with pytest.raises(RuleError, match="changed"):  # a parent whose page still shows the first choice
        rules.approve(house.db, first, at(18, 21))
    assert tile(house, meal, at(18, 21))["pick"]
    with pytest.raises(RuleError, match="over"):
        rules.tap_task(house.db, meal, DAY, at(19, 5), some)
    assert not tile(house, meal, at(19, 5))["pick"]
    rules.sweep(house.db, at(19, 5))
    assert house.scalar("SELECT COUNT(*) FROM misses") == 0
    rules.approve(house.db, second, at(19, 30))
    assert (house.balance(1), house.goal(at(19, 30))) == (5, 5)


def test_a_quick_bonus_comes_on_top_of_a_choice(house):
    meal, everything, some = house.meal(quick_bonus=1, quick_until="18:00")
    assert [c["value"] for c in tile(house, meal, at(17))["choices"]] == [6, 3]
    rules.tap_task(house.db, meal, DAY, at(17), some)
    rules.tap_task(house.db, meal, DAY, at(18, 5), everything)
    assert tile(house, meal, at(18, 6))["value"] == 5


def test_an_old_job_can_get_choices_without_losing_its_tap(house):
    job = house.task(1, title="Lunch", points=5)
    tap = rules.tap_task(house.db, job, DAY, at(12))
    house.db.execute("INSERT INTO task_options (task_id, title, points) VALUES (?, 'Ate all', 5), (?, 'Ate some', 2)", (job, job))
    shown = tile(house, job, at(13))
    assert (shown["state"], shown["value"], shown["pick"]) == ("pending", 5, True)
    rules.approve(house.db, tap, at(13))
    assert (house.balance(1), tile(house, job, at(13))["state"]) == (5, "done")


def test_a_job_worth_nothing_can_be_approved(house):
    rules.approve(house.db, rules.tap_task(house.db, house.task(1, 0), DAY, at(8)), at(9))
    assert house.scalar("SELECT COUNT(*) FROM ledger") == 0


def test_a_page_left_open_overnight_cannot_tap(house):
    job = house.task(1)
    tomorrow = DAY + timedelta(days=1)
    rules.tap_task(house.db, job, DAY, at(0, 0, tomorrow, 30))  # within the minute of grace
    with pytest.raises(RuleError):
        rules.tap_task(house.db, house.task(2), DAY, at(0, 2, tomorrow))
    with pytest.raises(RuleError):
        rules.tap_task(house.db, job, tomorrow, at(12))


def test_jobs_show_only_on_their_days(house):
    house.task(1, days=[0])
    house.task(1, due_date="2026-12-31")
    switched_off = house.task(1, active=0)
    assert rules.scheduled_tasks(house.db, DAY) == []
    with pytest.raises(RuleError):
        rules.tap_task(house.db, switched_off, DAY, at(9))
    assert len(rules.scheduled_tasks(house.db, date(2026, 12, 31))) == 1


# Misses, forgiveness and days off

def test_example_2_miss_costs_3_and_can_be_forgiven(house):
    house.earn(2, 10, at(9))
    art = house.task(2, **ART)
    rules.sweep(house.db, at(15, 59))
    assert house.balance(2) == 10
    assert tile(house, art, at(16))["state"] == "missed"
    rules.sweep(house.db, at(16, 1))
    shown = tile(house, art, at(16, 1))
    assert (shown["state"], shown["value"], shown["at"], house.balance(2)) == ("missed", -3, "4:00 pm", 7)

    miss = house.scalar("SELECT id FROM misses")
    rules.forgive(house.db, miss, at(17))
    rules.sweep(house.db, at(18))
    assert (house.balance(2), tile(house, art, at(18))["state"]) == (10, "closed")
    with pytest.raises(RuleError):
        rules.forgive(house.db, miss, at(18))
    with pytest.raises(RuleError):
        rules.tap_task(house.db, art, DAY, at(18))


def test_the_sweep_posts_a_miss_once_and_catches_up_after_days_off_line(house):
    house.earn(2, 30, at(9))
    house.task(2, **ART)
    for _ in range(3):
        rules.sweep(house.db, at(17, day=DAY + timedelta(days=2)))
    assert house.scalar("SELECT COUNT(*) FROM misses") == 3
    assert house.balance(2) == 21


def test_an_idle_sweep_does_not_write(house):
    house.task(2, **ART)
    before = house.db.total_changes
    rules.sweep(house.db, at(12))
    assert house.db.total_changes == before


def test_a_miss_without_a_penalty_is_recorded_and_costs_nothing(house):
    house.earn(1, 5, at(9))
    job = house.task(1, due_time="10:00")
    rules.sweep(house.db, at(11))
    assert (house.scalar("SELECT COUNT(*) FROM misses"), house.balance(1)) == (1, 5)
    assert tile(house, job, at(11))["value"] is None


def test_waiting_for_approval_counts_as_done_at_the_deadline(house):
    art = house.task(2, **ART)
    rules.tap_task(house.db, art, DAY, at(15, 59))
    rules.sweep(house.db, at(17))
    assert tile(house, art, at(17))["state"] == "pending"


def test_rejecting_after_the_deadline_makes_it_a_miss(house):
    house.earn(2, 10, at(9))
    tap = rules.tap_task(house.db, house.task(2, **ART), DAY, at(15, 59))
    rules.sweep(house.db, at(17))
    rules.reject(house.db, tap, at(17))
    assert house.balance(2) == 7


def test_a_job_added_after_its_deadline_starts_tomorrow(house):
    art = house.task(2, created=at(17), **ART)
    rules.sweep(house.db, at(18))
    assert board_view.kids(house.db, at(18))[1]["tiles"] == []
    with pytest.raises(RuleError):
        rules.tap_task(house.db, art, DAY, at(17))
    rules.sweep(house.db, at(17, day=DAY + timedelta(days=1)))
    assert house.scalar("SELECT on_date FROM misses") == "2026-12-31"


def test_a_day_off_forgives_misses_and_keeps_jobs_open(house):
    house.earn(2, 10, at(9))
    house.task(2, **ART)
    late = house.task(2, 4, due_time="18:00", miss_penalty=3)
    rules.sweep(house.db, at(17))
    rules.add_skip_day(house.db, DAY, "sick", at(17))
    assert house.balance(2) == 10
    rules.sweep(house.db, at(19))
    rules.approve(house.db, rules.tap_task(house.db, late, DAY, at(19)), at(19))
    assert house.balance(2) == 14


def test_removing_a_day_off_brings_its_deadlines_back(house):
    house.earn(2, 10, at(9))
    house.task(2, **ART)
    house.task(1, due_time="17:00")
    rules.add_skip_day(house.db, DAY, "", at(10))
    rules.sweep(house.db, at(18))
    rules.remove_skip_day(house.db, DAY, at(18))
    rules.sweep(house.db, at(18))
    assert (house.balance(2), house.scalar("SELECT COUNT(*) FROM misses")) == (7, 2)


# Kinds of day

def titles(house, child, now):
    return [t["title"] for t in board_view.kids(house.db, now)[child - 1]["tiles"]]


def test_each_kind_of_day_has_its_own_jobs_and_routines(house):
    rules.save_week(house.db, {1: {2: "school"}, 3: {2: "daycare"}}, at(0))
    for child in (1, 2, 3):
        house.task(child, title="Homework", day_types="school")
        house.task(child, title="Help cook", day_types="home")
        house.task(child, title="Set the table")
    house.bedtime(title="Early", day_types="school,daycare")
    house.bedtime(title="Late", day_types="home")
    assert titles(house, 1, at(9)) == ["Homework", "Set the table", "Early"]
    assert titles(house, 2, at(9)) == ["Help cook", "Set the table", "Late"]
    assert titles(house, 3, at(9)) == ["Set the table", "Early"]
    with pytest.raises(RuleError):
        rules.tap_task(house.db, house.task(2, day_types="school"), DAY, at(9))
    rules.add_skip_day(house.db, DAY, "holiday", at(9))
    assert titles(house, 1, at(9)) == ["Help cook", "Set the table", "Late"]


def test_the_newest_change_wins_and_other_days_stay_as_usual(house):
    rules.save_week(house.db, {1: dict.fromkeys(range(5), "school")}, at(0))
    rules.change_days(house.db, [1], DAY, DAY + timedelta(days=5), "home", at(8))
    rules.change_days(house.db, [1], DAY + timedelta(days=1), DAY + timedelta(days=1), "daycare", at(8))
    assert [rules.day_type(house.db, 1, DAY + timedelta(days=d)) for d in (-1, 0, 1, 5, 6)] == \
        ["school", "home", "daycare", "home", "school"]


def test_a_child_sent_home_loses_no_stars_for_school_jobs(house):
    rules.save_week(house.db, {2: {2: "school"}}, at(0))
    house.earn(2, 10, at(9))
    art = house.task(2, day_types="school", **ART)
    waiting = rules.tap_task(house.db, house.task(2, due_time="15:00", miss_penalty=2, day_types="school"), DAY, at(14))
    rules.sweep(house.db, at(17))
    assert house.balance(2) == 7
    rules.change_days(house.db, [2], DAY, DAY, "home", at(17))
    rules.reject(house.db, waiting, at(17))
    rules.sweep(house.db, at(18))
    assert (house.balance(2), tile(house, art, at(18))["state"]) == (10, "closed")


def test_a_job_that_arrives_after_its_time_is_not_missed(house):
    house.earn(2, 10, at(9))
    late = house.task(2, day_types="school", **ART)
    later = house.task(2, due_time="19:00", miss_penalty=2, day_types="school")
    rules.sweep(house.db, at(17))
    rules.change_days(house.db, [2], DAY, DAY, "school", at(17))
    rules.sweep(house.db, at(17, 5))
    assert (house.balance(2), tile(house, late, at(17, 5))["state"], tile(house, later, at(17, 5))["state"]) == (10, "closed", "open")
    rules.sweep(house.db, at(20))
    assert house.balance(2) == 8


def test_a_routine_already_begun_stays_when_the_day_changes(house):
    rules.save_week(house.db, {2: {2: "school"}}, at(0))
    _, steps = house.bedtime(title="Early", day_types="school")
    tick(house, steps[:1], at(8))
    rules.change_days(house.db, [1, 2], DAY, DAY, "home", at(9))
    assert titles(house, 2, at(9)) == ["Early"]
    tick(house, steps[1:], at(9))
    assert house.balance(2) == 9


# Balances never go below zero

def test_a_deduction_takes_only_what_the_child_has_and_leaves_no_debt(house):
    house.earn(2, 1, at(9))
    house.task(2, **ART)
    rules.sweep(house.db, at(17))
    assert house.balance(2) == 0
    house.earn(2, 5, at(17))
    assert house.balance(2) == 5
    rules.forgive(house.db, house.scalar("SELECT id FROM misses"), at(18))
    assert house.balance(2) == 6
    assert rules.adjust(house.db, 2, -10, "Unkind words", at(19)) == -6


# Manual points and rewards

def test_manual_points_need_a_reason_and_an_amount(house):
    for delta, reason in ((2, "  "), (0, "Nothing"), (-1, "Nothing to take")):
        with pytest.raises(RuleError):
            rules.adjust(house.db, 3, delta, reason, at(12))


def test_undo_works_once_and_takes_at_most_what_is_left(house):
    rules.adjust(house.db, 1, 50, "Typing mistake", at(9))
    award = house.scalar("SELECT id FROM ledger")
    rules.adjust(house.db, 1, -45, "Other", at(10))
    rules.undo_adjustment(house.db, award, at(11))
    assert (house.balance(1), house.goal(at(11))) == (0, 0)
    with pytest.raises(RuleError):
        rules.undo_adjustment(house.db, award, at(12))


def test_an_undone_approval_waits_again_and_can_be_decided_anew(house):
    house.now = at(17)
    room = house.task(1, **ROOM)
    tap = rules.tap_task(house.db, room, DAY, at(17, 42))
    rules.approve(house.db, tap, at(18, 30))
    assert rules.undo_approval(house.db, tap, at(18, 40)) == (15, 15)
    assert (house.balance(1), house.goal(at(19)), rules.week_stars(house.db, 1, at(19))) == (0, 0, 0)
    assert tile(house, room, at(18, 41))["state"] == "pending"
    with pytest.raises(RuleError):
        rules.undo_approval(house.db, tap, at(18, 42))
    again = house.scalar("SELECT id FROM completions WHERE status = 'pending'")
    rules.approve(house.db, again, at(18, 50))
    assert (house.balance(1), house.goal(at(19)), rules.week_stars(house.db, 1, at(19))) == (15, 15, 15)
    rules.undo_approval(house.db, again, at(18, 55))
    rules.reject(house.db, house.scalar("SELECT id FROM completions WHERE status = 'pending'"), at(19))
    assert (tile(house, room, at(19))["state"], house.balance(1)) == ("open", 0)


def test_undoing_an_approval_keeps_the_choice(house):
    meal, _, some = house.meal()
    tap = rules.tap_task(house.db, meal, DAY, at(17), some)
    rules.approve(house.db, tap, at(18))
    rules.undo_approval(house.db, tap, at(18, 1))
    assert tile(house, meal, at(18, 2))["choice"] == "Ate some"


def test_undoing_an_approval_after_its_stars_were_spent(house):
    """The goal loses all 20 and the child the 5 that are left. Approving the same tap again puts it back exactly."""
    house.earn(1, 20, at(9))
    rules.request_reward(house.db, 1, 1, at(10))
    rules.decide_reward(house.db, 1, True, at(10))
    for tap in (1, 2, 3):
        assert rules.undo_approval(house.db, tap, at(11)) == (20, 5)
        assert (house.balance(1), house.goal(at(11))) == (0, 0)
        rules.approve(house.db, tap + 1, at(12))
        assert (house.balance(1), house.goal(at(12))) == (5, 20)


def test_a_job_done_again_after_an_undo_pays_in_full(house):
    job = house.task(1, 20)
    rules.approve(house.db, rules.tap_task(house.db, job, DAY, at(9)), at(9))
    rules.request_reward(house.db, 1, 1, at(10))
    rules.decide_reward(house.db, 1, True, at(10))
    rules.undo_approval(house.db, 1, at(11))
    rules.reject(house.db, 2, at(11))
    rules.approve(house.db, rules.tap_task(house.db, job, DAY, at(12)), at(12))
    assert (house.balance(1), house.goal(at(12))) == (20, 20)


def test_an_undone_reward_gives_the_stars_back_and_waits_again(house):
    house.earn(1, 20, at(9))
    rules.request_reward(house.db, 1, 1, at(10))
    rules.decide_reward(house.db, 1, True, at(10))
    rules.undo_reward(house.db, 1, at(11))
    assert (house.balance(1), house.goal(at(11)), rules.available(house.db, 1)) == (20, 20, 5)
    with pytest.raises(RuleError):
        rules.undo_reward(house.db, 1, at(11))
    rules.decide_reward(house.db, 2, True, at(12))
    assert house.balance(1) == 5
    house.earn(1, 20, at(12))
    rules.request_reward(house.db, 1, 1, at(13))  # asked again before the undo: one request is enough
    rules.undo_reward(house.db, 2, at(13))
    assert (house.balance(1), house.scalar("SELECT COUNT(*) FROM redemptions WHERE status = 'pending'")) == (40, 1)


def test_undoing_an_approval_that_paid_nothing(house):
    tap = rules.tap_task(house.db, house.task(1, 0), DAY, at(9))
    rules.approve(house.db, tap, at(9))
    assert rules.undo_approval(house.db, tap, at(10)) == (0, 0)
    assert house.scalar("SELECT COUNT(*) FROM completions WHERE status = 'pending'") == 1


def test_a_routine_step_is_not_an_approval(house):
    _, steps = house.bedtime()
    with pytest.raises(RuleError):
        rules.undo_approval(house.db, rules.tap_step(house.db, steps[0], 1, DAY, at(9)), at(10))


def test_undoing_an_award_that_is_already_spent_is_still_recorded(house):
    rules.adjust(house.db, 1, 5, "Mistake", at(9))
    rules.adjust(house.db, 1, -5, "Other", at(10))
    rules.undo_adjustment(house.db, 1, at(11))
    assert (house.balance(1), house.goal(at(11))) == (0, 0)


def test_open_requests_hold_their_stars(house):
    house.earn(1, 20, at(9))
    house.db.execute("INSERT INTO rewards (title, cost) VALUES ('Candy', 10)")
    rules.request_reward(house.db, 1, 1, at(10))
    with pytest.raises(RuleError):
        rules.request_reward(house.db, 2, 1, at(10))
    assert house.balance(1) == 20
    rules.decide_reward(house.db, 1, True, at(11))
    with pytest.raises(RuleError):
        rules.decide_reward(house.db, 1, True, at(11))
    assert house.balance(1) == 5


def test_a_reward_cannot_be_approved_once_the_stars_are_gone(house):
    house.earn(1, 15, at(9))
    rules.request_reward(house.db, 1, 1, at(10))
    rules.adjust(house.db, 1, -5, "Unkind words", at(10))
    with pytest.raises(RuleError):
        rules.decide_reward(house.db, 1, True, at(11))
    rules.decide_reward(house.db, 1, False, at(11))
    assert house.balance(1) == 10


# Family goal

def test_example_3_spending_does_not_reduce_the_goal(house):
    for child, stars in ((3, 40), (1, 30), (2, 20)):
        house.earn(child, stars, at(9))
    rules.request_reward(house.db, 1, 3, at(10))
    rules.decide_reward(house.db, 1, True, at(10))
    assert (house.balance(3), house.goal(at(12))) == (25, 90)


def test_goal_counts_awards_and_misses_but_not_manual_deductions(house):
    rules.adjust(house.db, 2, 6, "Kind words", at(9))
    rules.adjust(house.db, 2, -2, "Unkind words", at(10))
    assert house.goal(at(11)) == 6
    house.task(2, **ART)
    rules.sweep(house.db, at(17))
    assert (house.goal(at(17)), house.balance(2)) == (3, 1)


def test_the_jar_shows_what_each_child_put_in_and_never_ranks_them(house):
    house.earn(1, 5, at(10))
    house.earn(2, 20, at(10))
    rules.adjust(house.db, 2, -4, "Took a toy", at(11))
    goal = rules.running_goals(house.db, at(12))[0]
    jar = lambda: board_view.goal_jar(house.db, goal["id"], at(20))
    assert [(c["name"], c["gave"]) for c in jar()["givers"]] == [("Otis", 5), ("Wren", 20), ("Juniper", 0)]
    assert (jar()["earned"], jar()["lost"]) == (25, 0)
    assert sum(c["height"] for c in jar()["givers"]) == jar()["percent"] == 5
    # A child who only lost stars, here some from before this goal, is at 0 and not below. A child who left the board
    # keeps their part.
    rules.adjust(house.db, 3, 5, "Kind words", at(12, day=date(2026, 12, 24)))
    house.task(3, 10, miss_penalty=3, due_time="17:00")
    rules.sweep(house.db, at(18))
    house.db.execute("UPDATE children SET active = 0 WHERE id = 2")
    assert [c["gave"] for c in jar()["givers"]] == [5, 20, 0]
    assert (jar()["earned"], jar()["lost"]) == (22, 3)
    assert board_view.goal_jar(house.db, 99, at(20)) is None


def test_the_goal_week_ends_friday_and_a_late_approval_counts_for_the_day_of_the_tap(house):
    friday, saturday = date(2027, 1, 1), date(2027, 1, 2)
    tap = rules.tap_task(house.db, house.task(1), friday, at(21, day=friday))
    old = rules.running_goals(house.db, at(23, 59, friday))[0]
    rules.sweep(house.db, at(8, day=saturday))
    rules.approve(house.db, tap, at(8, day=saturday))
    new = rules.running_goals(house.db, at(8, day=saturday))[0]
    assert (old["ends_on"], new["starts_on"], new["ends_on"]) == ("2027-01-01", "2027-01-02", "2027-01-08")
    assert (rules.goal_progress(house.db, old), house.goal(at(8, day=saturday))) == (10, 0)
    assert rules.week_stars(house.db, 1, at(8, day=saturday)) == 0


# Routines

def tick(house, steps, now, child=2):
    for step in steps:
        rules.tap_step(house.db, step, child, now.date(), now)


def test_example_5_routine_pays_steps_and_one_bonus(house):
    routine, steps = house.bedtime()
    row = rules.scheduled_routines(house.db, DAY, 2)[0]
    assert board_view.routine_tile(house.db, row, 2, at(20))["value"] == 9
    tick(house, steps[:3], at(20, 10))
    assert house.balance(2) == 3
    tick(house, steps[3:], at(20, 10))
    shown = board_view.routine_tile(house.db, row, 2, at(21))
    assert (house.balance(2), shown["state"], shown["value"], shown["bonus_won"]) == (9, "done", 9, True)
    with pytest.raises(RuleError):
        tick(house, steps[:1], at(20, 11))


def test_one_late_step_loses_the_bonus_but_keeps_the_step_stars(house):
    _, steps = house.bedtime()
    tick(house, steps[:3], at(20, 10))
    tick(house, steps[3:], at(20, 31))
    assert house.balance(2) == 4


def test_children_do_a_shared_routine_separately(house):
    _, steps = house.bedtime(children=(1, 2))
    tick(house, steps[:2], at(20), 1)
    tick(house, steps[2:], at(20), 2)
    assert (house.balance(1), house.balance(2)) == (2, 2)
    with pytest.raises(RuleError):
        tick(house, steps, at(20), 3)


def test_an_unfinished_routine_closes_without_a_miss(house):
    _, steps = house.bedtime(due_time="21:00")
    tick(house, steps[:1], at(20))
    rules.sweep(house.db, at(21, 5))
    row = rules.scheduled_routines(house.db, DAY, 2)[0]
    shown = board_view.routine_tile(house.db, row, 2, at(21, 5))
    assert (shown["state"], shown["value"], house.scalar("SELECT COUNT(*) FROM misses")) == ("closed", 1, 0)
    with pytest.raises(RuleError):
        tick(house, steps[1:2], at(21, 5))


def test_deadlines_survive_the_clock_change(house):
    """New York goes back an hour on 1 November 2026; 16:00 is then 21:00 UTC."""
    before, after = date(2026, 10, 31), date(2026, 11, 1)
    house.db.execute("UPDATE settings SET value = ? WHERE key = 'swept_until'", (rules.to_utc(at(12, day=before)),))
    house.task(2, created=at(12, day=before), **ART)
    rules.sweep(house.db, at(15, 59, after))
    assert house.scalar("SELECT COUNT(*) FROM misses") == 1
    rules.sweep(house.db, at(16, 1, after))
    assert house.scalar("SELECT COUNT(*) FROM misses") == 2


# Several goals, and tiers

def test_every_star_counts_toward_each_running_goal_and_the_weekly_one_repeats(house):
    house.db.execute("INSERT INTO family_goals (title, target, starts_on, ends_on) "
                     "VALUES ('Camping', 1500, '2026-12-28', '2027-01-31')")
    house.earn(1, 40, at(9))
    assert [(g["title"], rules.goal_progress(house.db, g)) for g in rules.running_goals(house.db, at(10))] == \
        [("Movie trip", 40), ("Camping", 40)]
    later = at(8, day=date(2027, 1, 13))  # two goal weeks on, with nobody looking in between
    rules.sweep(house.db, later)
    house.earn(1, 5, later)
    weekly, camping = rules.running_goals(house.db, later)
    assert (weekly["starts_on"], rules.goal_progress(house.db, weekly)) == ("2027-01-09", 5)
    assert rules.goal_progress(house.db, camping) == 45
    assert house.balance(1) == 45  # stars to spend do not start over either
    assert [g["ends_on"] for g in rules.ended_goals(house.db, later)] == ["2027-01-08"]
    rules.sweep(house.db, at(8, day=date(2027, 2, 1)))
    assert [g["title"] for g in rules.running_goals(house.db, at(8, day=date(2027, 2, 1)))] == ["Movie trip"]


def test_tiers_are_reached_one_after_the_other(house):
    house.db.execute("""UPDATE family_goals SET target = 30, tiers = '[{"title": "Arcade", "icon": null, "target": 40}]'""")
    for earned, after, next_title, to_go in ((20, 20, "Movie trip", 10), (15, 35, "Arcade", 5), (5, 40, None, None)):
        house.earn(1, earned, at(9))
        goal = board_view.board(house.db, at(10))["goals"][0]
        assert (goal["earned"], goal["target"]) == (after, 40)
        assert (goal["next"] and (goal["next"]["title"], goal["next"]["to_go"])) == (next_title and (next_title, to_go))


# What fades from the board

def on_board(house, now, child=1):
    """Titles on the board, and those behind the line at the bottom."""
    rules.sweep(house.db, now)
    kid = board_view.kids(house.db, now)[child - 1]
    return [t["title"] for t in kid["shown"]], [t["title"] for t in kid["past"]]


def test_a_waiting_job_stays_and_an_approved_one_leaves_after_a_minute(house):
    tap = rules.tap_task(house.db, house.task(1, title="Dishes", due_time="17:00"), DAY, at(16))
    assert on_board(house, at(18)) == (["Dishes"], [])
    rules.approve(house.db, tap, at(18))
    assert on_board(house, at(18, 0, second=59)) == (["Dishes"], [])
    assert on_board(house, at(18, 1)) == ([], ["Dishes"])


def test_an_expired_job_leaves_once_and_does_not_come_back(house):
    house.task(1, title="Dishes", due_time="17:00")
    assert on_board(house, at(17, 0, second=30)) == (["Dishes"], [])
    for now in (at(17, 1), at(17, 1, second=25), at(17, 2)):
        assert on_board(house, now) == ([], ["Dishes"])


def test_a_late_job_sent_back_is_seen_as_missed_before_it_leaves(house):
    tap = rules.tap_task(house.db, house.task(1, title="Dishes", due_time="17:00"), DAY, at(16))
    rules.reject(house.db, tap, at(18))
    assert on_board(house, at(18, 0, second=30)) == (["Dishes"], [])
    assert on_board(house, at(18, 1)) == ([], ["Dishes"])


def test_a_finished_or_closed_routine_leaves(house):
    _, steps = house.bedtime(due_time="21:00")
    for step in steps:
        rules.tap_step(house.db, step, 1, DAY, at(20))
    assert on_board(house, at(20, 2)) == ([], ["Bedtime"])
    assert on_board(house, at(20, 2), child=2) == (["Bedtime"], [])
    assert on_board(house, at(21, 1), child=2) == ([], ["Bedtime"])


def test_a_miss_forgiven_by_a_day_off_stays_away(house):
    house.task(1, title="Dishes", due_time="17:00")
    on_board(house, at(17, 5))
    rules.add_skip_day(house.db, DAY, "", at(18))
    assert on_board(house, at(18, 1)) == ([], ["Dishes"])


# Taking back a tap

def test_a_second_tap_takes_a_waiting_job_back(house):
    room = house.task(1, **ROOM)
    tap = rules.tap_task(house.db, room, DAY, at(17, 42))
    with pytest.raises(RuleError, match="double"):
        rules.take_back_tap(house.db, tap, at(17, 42, second=1))
    assert tile(house, room, at(17, 43))["back"] == tap
    rules.take_back_tap(house.db, tap, at(17, 43))
    with pytest.raises(RuleError):  # the other half of a double tap
        rules.tap_task(house.db, room, DAY, at(17, 43, second=1))
    assert tile(house, room, at(17, 43))["state"] == "open"
    rules.tap_task(house.db, room, DAY, at(18, 5))
    assert tile(house, room, at(18, 5))["value"] == 10  # worth what it is worth now


def test_a_tap_is_not_taken_back_once_a_parent_decided_or_the_time_is_up(house):
    room, other = house.task(1, **ROOM), house.task(1, **ROOM)
    tap = rules.tap_task(house.db, room, DAY, at(17))
    rules.approve(house.db, tap, at(17, 1))
    with pytest.raises(RuleError, match="already decided"):
        rules.take_back_tap(house.db, tap, at(17, 2))
    assert (house.balance(1), tile(house, room, at(17, 2))["back"]) == (15, None)
    late = rules.tap_task(house.db, other, DAY, at(19))
    assert tile(house, other, at(20, 5))["back"] is None
    with pytest.raises(RuleError, match="over"):
        rules.take_back_tap(house.db, late, at(20, 5))
    assert tile(house, other, at(20, 5))["state"] == "pending"


def test_a_job_taken_back_is_missed_when_it_is_not_done(house):
    art = house.task(2, **ART)
    rules.take_back_tap(house.db, rules.tap_task(house.db, art, DAY, at(15)), at(15, 1))
    rules.sweep(house.db, at(16, 5))
    assert tile(house, art, at(16, 5))["state"] == "missed"


def test_a_choice_can_be_taken_back(house):
    meal, everything, some = house.meal()
    rules.take_back_tap(house.db, rules.tap_task(house.db, meal, DAY, at(17), some), at(17, second=1))
    assert tile(house, meal, at(17))["choice"] is None
    rules.tap_task(house.db, meal, DAY, at(17), everything)


# Extras on top of a job

def test_extras_are_added_while_the_job_waits_also_after_its_time(house):
    meal, everything, _ = house.meal(due_time="19:30", quick_bonus=1, quick_until="18:30")
    dishes, manners = house.extras(meal)
    with pytest.raises(RuleError, match="waits"):
        rules.tap_extra(house.db, meal, dishes, True, DAY, at(18))
    first = rules.tap_task(house.db, meal, DAY, at(18), everything)
    second = rules.tap_extra(house.db, meal, dishes, True, DAY, at(19, 40))
    shown = tile(house, meal, at(19, 41))
    assert (shown["value"], shown["base"], shown["back"], shown["pick"], shown["added"]) == (8, 6, None, True, ["🍽️"])
    with pytest.raises(RuleError, match="changed"):  # a parent whose page does not show the extra yet
        rules.approve(house.db, first, at(19, 42))
    with pytest.raises(RuleError, match="Already"):
        rules.tap_extra(house.db, meal, dishes, True, DAY, at(19, 43))
    rules.approve(house.db, second, at(19, 45))
    assert (house.balance(1), house.goal(at(20))) == (8, 8)
    assert house.scalar("SELECT reason FROM ledger") == "Dinner: Ate all + Dishes away"
    with pytest.raises(RuleError, match="waits"):
        rules.tap_extra(house.db, meal, manners, True, DAY, at(19, 50))


def test_an_extra_is_taken_off_again_but_not_by_a_double_tap(house):
    job = house.task(1, points=3)
    dishes, _ = house.extras(job)
    rules.tap_task(house.db, job, DAY, at(17))
    rules.tap_extra(house.db, job, dishes, True, DAY, at(17, 1))
    with pytest.raises(RuleError, match="double"):
        rules.tap_extra(house.db, job, dishes, False, DAY, at(17, 1, second=1))
    assert tile(house, job, at(17, 2))["value"] == 5
    rules.tap_extra(house.db, job, dishes, False, DAY, at(17, 2))
    assert (tile(house, job, at(17, 3))["value"], tile(house, job, at(17, 3))["added"]) == (3, [])


def test_extras_stay_when_the_child_picks_another_choice(house):
    meal, everything, some = house.meal()
    dishes, _ = house.extras(meal)
    rules.tap_task(house.db, meal, DAY, at(17), some)
    rules.tap_extra(house.db, meal, dishes, True, DAY, at(17, 1))
    tap = rules.tap_task(house.db, meal, DAY, at(17, 5), everything)
    rules.approve(house.db, tap, at(18))
    assert house.balance(1) == 7


def test_a_parent_unticks_one_extra_and_ticks_another(house):
    meal, everything, _ = house.meal()
    dishes, manners = house.extras(meal)
    elsewhere, _ = house.extras(house.task(1))
    rules.tap_task(house.db, meal, DAY, at(17), everything)
    tap = rules.tap_extra(house.db, meal, manners, True, DAY, at(17, 1))
    row = rules.approve(house.db, tap, at(18), [dishes, elsewhere])
    assert (house.balance(1), row["title"]) == (7, "Dinner: Ate all + Dishes away")
    assert tile(house, meal, at(18, 1))["value"] == 7


def test_an_approval_given_again_with_fewer_extras_leaves_no_debt(house):
    meal, _, some = house.meal()
    dishes, manners = house.extras(meal)
    rules.tap_task(house.db, meal, DAY, at(17), some)
    rules.tap_extra(house.db, meal, dishes, True, DAY, at(17, 1))
    tap = rules.tap_extra(house.db, meal, manners, True, DAY, at(17, 2))
    rules.approve(house.db, tap, at(18))
    rules.adjust(house.db, 1, -4, "Spent", at(18, 1))
    assert rules.undo_approval(house.db, tap, at(18, 2)) == (5, 1)
    again = house.scalar("SELECT id FROM completions WHERE status = 'pending'")
    rules.approve(house.db, again, at(18, 3), [])
    assert (house.balance(1), house.goal(at(18, 4))) == (0, 2)
    rules.undo_approval(house.db, again, at(18, 5))
    last = house.scalar("SELECT id FROM completions WHERE status = 'pending'")
    rules.approve(house.db, last, at(18, 6), [dishes, manners])
    assert house.balance(1) == 1
