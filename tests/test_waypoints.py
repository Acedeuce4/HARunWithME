"""Tests for the waypoint planner.

Waypoint duplication is the likeliest bug in this design, so these are the
tests that matter most for followers' phones.
"""

from __future__ import annotations

import pytest

from custom_components.run_with_me.notifier import (
    WAYPOINT_FINAL,
    WAYPOINT_HALFWAY,
    WAYPOINT_INTERVAL,
    WaypointPlanner,
    auto_interval,
)


@pytest.mark.parametrize(
    ("target_m", "expected"),
    [
        (None, 1000.0),
        (0, 1000.0),
        (3000, 1000.0),
        (5000, 1000.0),
        (10_000, 2000.0),
        (15_000, 2000.0),
        (21_097, 5000.0),
        (42_195, 5000.0),
    ],
)
def test_auto_interval_scales_with_target(target_m: float | None, expected: float) -> None:
    """Interval scales so a marathon does not send 42 notifications."""
    assert auto_interval(target_m) == expected


def _walk(planner: WaypointPlanner, total_m: float, step_m: float = 25.0) -> list:
    """Advance distance in small steps, collecting every milestone reached."""
    reached = []
    distance = 0.0
    while distance <= total_m:
        reached.extend(planner.reached(distance))
        distance += step_m
    return reached


def test_each_milestone_fires_exactly_once() -> None:
    """A 10 km run produces one notification per milestone, no repeats."""
    planner = WaypointPlanner()
    planner.configure(10_000)
    reached = _walk(planner, 10_000)

    distances = [waypoint.distance_m for waypoint in reached]
    assert len(distances) == len(set(distances)), "a milestone fired twice"
    # 2 km intervals, plus halfway at 5 km and the final kilometre at 9 km.
    assert sorted(distances) == [2000.0, 4000.0, 5000.0, 6000.0, 8000.0, 9000.0]
    assert distances == sorted(distances), "milestones must arrive in order"

    kinds = {waypoint.distance_m: waypoint.kind for waypoint in reached}
    assert kinds[5000.0] == WAYPOINT_HALFWAY
    assert kinds[9000.0] == WAYPOINT_FINAL
    assert kinds[2000.0] == WAYPOINT_INTERVAL


def test_halfway_wins_when_it_lands_on_an_interval() -> None:
    """A coinciding halfway and interval mark produce one update, not two."""
    planner = WaypointPlanner()
    planner.configure(8000)  # 2 km intervals, halfway at 4 km
    reached = _walk(planner, 8000)

    distances = [waypoint.distance_m for waypoint in reached]
    assert distances.count(4000.0) == 1
    kinds = {waypoint.distance_m: waypoint.kind for waypoint in reached}
    assert kinds[4000.0] == WAYPOINT_HALFWAY
    assert kinds[2000.0] == WAYPOINT_INTERVAL


def test_no_milestone_is_emitted_at_or_past_the_target() -> None:
    """The finish is announced by the summary, not by a waypoint."""
    planner = WaypointPlanner()
    planner.configure(5000)
    reached = _walk(planner, 6000)
    assert all(waypoint.distance_m < 5000 for waypoint in reached)


def test_a_single_long_step_still_emits_each_milestone_once() -> None:
    """Jumping 6 km in one update emits the milestones it passed, in order."""
    planner = WaypointPlanner()
    planner.configure(10_000)
    reached = planner.reached(6100)
    assert [waypoint.distance_m for waypoint in reached] == [
        2000.0,
        4000.0,
        5000.0,
        6000.0,
    ]
    assert planner.reached(6100) == []


def test_free_run_milestones_are_open_ended() -> None:
    """A free run keeps announcing every kilometre with no finish line."""
    planner = WaypointPlanner()
    planner.configure(None)
    reached = _walk(planner, 3500)
    assert [waypoint.distance_m for waypoint in reached] == [1000.0, 2000.0, 3000.0]
    assert all(waypoint.kind == WAYPOINT_INTERVAL for waypoint in reached)


def test_interval_override_is_respected() -> None:
    """An explicit interval overrides the automatic scaling."""
    planner = WaypointPlanner()
    planner.configure(10_000, interval_override=500)
    reached = _walk(planner, 2000)
    assert [waypoint.distance_m for waypoint in reached] == [500.0, 1000.0, 1500.0, 2000.0]


def test_short_target_has_no_final_kilometre_marker() -> None:
    """On a 2 km run, a 'final kilometre' marker would be nonsense."""
    planner = WaypointPlanner()
    planner.configure(2000)
    reached = _walk(planner, 2000)
    assert all(waypoint.kind != WAYPOINT_FINAL for waypoint in reached)


def test_next_mark_advances_and_ends_at_the_target() -> None:
    """The next-waypoint sensor points at the upcoming milestone."""
    planner = WaypointPlanner()
    planner.configure(10_000)
    assert planner.next_mark_m == 2000.0
    planner.reached(2100)
    assert planner.next_mark_m == 4000.0
    planner.reached(9500)
    assert planner.next_mark_m == 10_000.0


def test_restore_does_not_resend_fired_milestones() -> None:
    """After a restart, followers are not notified of the same kilometre twice."""
    planner = WaypointPlanner()
    planner.configure(10_000)
    _walk(planner, 6100)
    snapshot = planner.to_dict()

    restored = WaypointPlanner()
    restored.restore(snapshot)
    assert restored.reached(6100) == []
    assert [waypoint.distance_m for waypoint in restored.reached(8100)] == [8000.0]


def test_restore_of_a_free_run_keeps_its_place() -> None:
    """Open-ended milestones resume from the next unannounced kilometre."""
    planner = WaypointPlanner()
    planner.configure(None)
    _walk(planner, 2500)
    restored = WaypointPlanner()
    restored.restore(planner.to_dict())
    assert restored.reached(2600) == []
    assert [waypoint.distance_m for waypoint in restored.reached(3100)] == [3000.0]
