"""Tests for the metric engine.

These only need ``homeassistant`` importable, not a running instance.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from custom_components.run_with_me.metrics import (
    REJECT_ACCURACY,
    REJECT_DUPLICATE,
    REJECT_JITTER,
    REJECT_TELEPORT,
    MetricsConfig,
    MetricsEngine,
    format_duration,
    format_pace,
)
from custom_components.run_with_me.models import TrackPoint

from .helpers import START_LAT, START_LON, metres_to_dlat, straight_track

T0 = datetime(2026, 1, 1, 8, 0, 0, tzinfo=UTC)


def feed(engine: MetricsEngine, points: list[TrackPoint]) -> list:
    """Feed every point and return the results."""
    return [engine.add_point(point) for point in points]


def test_distance_matches_ground_truth() -> None:
    """A 10 km synthetic track measures 10 km to within 1%."""
    engine = MetricsEngine()
    engine.start(T0)
    feed(engine, straight_track(10_000, step_m=10, start=T0))
    assert engine.distance_m == pytest.approx(10_000, rel=0.01)


def test_rejects_coarse_accuracy() -> None:
    """Fixes worse than the accuracy limit never reach the distance total."""
    engine = MetricsEngine(MetricsConfig(max_accuracy=30))
    engine.start(T0)
    engine.add_point(
        TrackPoint(timestamp=T0, latitude=START_LAT, longitude=START_LON, accuracy=5)
    )
    result = engine.add_point(
        TrackPoint(
            timestamp=T0 + timedelta(seconds=10),
            latitude=START_LAT + metres_to_dlat(50),
            longitude=START_LON,
            accuracy=120,
        )
    )
    assert result.accepted is False
    assert result.reason == REJECT_ACCURACY
    assert engine.distance_m == 0.0


def test_rejects_standing_still_jitter() -> None:
    """Sub-noise-floor wander adds no distance over a long stationary spell."""
    engine = MetricsEngine(MetricsConfig(min_move=5.0))
    engine.start(T0)
    engine.add_point(
        TrackPoint(timestamp=T0, latitude=START_LAT, longitude=START_LON, accuracy=4)
    )
    for index in range(1, 61):
        # Alternating 3 m wobble, the classic phone-at-rest GPS pattern.
        wobble = 3.0 if index % 2 else -3.0
        result = engine.add_point(
            TrackPoint(
                timestamp=T0 + timedelta(seconds=index * 5),
                latitude=START_LAT + metres_to_dlat(wobble),
                longitude=START_LON,
                accuracy=4,
            )
        )
        assert result.reason == REJECT_JITTER
    assert engine.distance_m == 0.0
    assert engine.moving_s == 0.0


def test_rejects_teleport_but_recovers() -> None:
    """A tower jump is dropped, and the filter relaxes as the gap widens."""
    engine = MetricsEngine(MetricsConfig(max_speed=10.0))
    engine.start(T0)
    engine.add_point(
        TrackPoint(timestamp=T0, latitude=START_LAT, longitude=START_LON, accuracy=5)
    )
    jump = engine.add_point(
        TrackPoint(
            timestamp=T0 + timedelta(seconds=5),
            latitude=START_LAT + metres_to_dlat(2000),
            longitude=START_LON,
            accuracy=5,
        )
    )
    assert jump.reason == REJECT_TELEPORT
    assert engine.distance_m == 0.0

    # Same displacement, but an hour later: physically possible, so accepted.
    later = engine.add_point(
        TrackPoint(
            timestamp=T0 + timedelta(seconds=3600),
            latitude=START_LAT + metres_to_dlat(2000),
            longitude=START_LON,
            accuracy=5,
        )
    )
    assert later.accepted is True


def test_rejects_duplicate_timestamps() -> None:
    """Out-of-order samples are ignored."""
    engine = MetricsEngine()
    engine.start(T0)
    engine.add_point(
        TrackPoint(
            timestamp=T0 + timedelta(seconds=10),
            latitude=START_LAT,
            longitude=START_LON,
            accuracy=5,
        )
    )
    result = engine.add_point(
        TrackPoint(
            timestamp=T0 + timedelta(seconds=5),
            latitude=START_LAT + metres_to_dlat(20),
            longitude=START_LON,
            accuracy=5,
        )
    )
    assert result.reason == REJECT_DUPLICATE


def test_moving_time_excludes_a_traffic_light() -> None:
    """Standing at a crossing counts as elapsed time but not moving time."""
    engine = MetricsEngine()
    engine.start(T0)
    first = straight_track(1000, step_m=10, start=T0)
    feed(engine, first)
    moving_after_first = engine.moving_s

    # Two minutes of not moving, reported as repeated identical positions.
    stop_start = first[-1].timestamp
    for index in range(1, 25):
        engine.add_point(
            TrackPoint(
                timestamp=stop_start + timedelta(seconds=index * 5),
                latitude=first[-1].latitude,
                longitude=first[-1].longitude,
                accuracy=5,
            )
        )

    assert engine.moving_s == pytest.approx(moving_after_first)
    resumed_at = stop_start + timedelta(seconds=120)
    assert engine.elapsed_s(resumed_at) == pytest.approx(420, abs=1)
    # Average pace uses moving time, so the stop must not slow it down.
    assert engine.average_pace_s_per_km(resumed_at) == pytest.approx(300, rel=0.02)


def test_splits_fire_once_with_correct_pace() -> None:
    """Each kilometre produces exactly one split at the expected pace."""
    engine = MetricsEngine(MetricsConfig(split_distance=1000))
    engine.start(T0)
    # Overshoot slightly: the synthetic track is built from a spherical
    # metres-per-degree approximation, while the engine measures with Vincenty,
    # so an exactly-5000 m track lands a couple of metres short of the mark.
    feed(engine, straight_track(5050, step_m=10, pace_s_per_km=300, start=T0))

    assert len(engine.splits) == 5
    assert [split.index for split in engine.splits] == [1, 2, 3, 4, 5]
    for split in engine.splits:
        assert split.pace_s_per_km == pytest.approx(300, rel=0.02)
        assert split.split_distance_m == pytest.approx(1000, rel=0.01)
    # Cumulative elapsed times increase by one split each time.
    elapsed = [split.elapsed_s for split in engine.splits]
    assert elapsed == sorted(elapsed)
    assert elapsed[-1] == pytest.approx(1500, rel=0.02)


def test_big_jump_emits_every_crossed_split() -> None:
    """A single long segment still closes each kilometre it passes."""
    engine = MetricsEngine(MetricsConfig(split_distance=1000, max_speed=1000))
    engine.start(T0)
    engine.add_point(
        TrackPoint(timestamp=T0, latitude=START_LAT, longitude=START_LON, accuracy=5)
    )
    engine.add_point(
        TrackPoint(
            timestamp=T0 + timedelta(seconds=900),
            latitude=START_LAT + metres_to_dlat(3050),
            longitude=START_LON,
            accuracy=5,
        )
    )
    assert [split.index for split in engine.splits] == [1, 2, 3]
    # Each split's crossing time is interpolated along the single segment,
    # so they are evenly spaced rather than all stamped at the end.
    elapsed = [split.elapsed_s for split in engine.splits]
    assert elapsed[0] < elapsed[1] < elapsed[2]


def test_manual_lap_keeps_automatic_grid() -> None:
    """A lap closes the split early without shifting the kilometre marks."""
    engine = MetricsEngine(MetricsConfig(split_distance=1000))
    engine.start(T0)
    points = straight_track(1500, step_m=10, start=T0)
    feed(engine, points[: len(points) // 2])  # ~750 m

    lap = engine.add_manual_lap(points[len(points) // 2].timestamp)
    assert lap is not None
    assert lap.manual is True
    assert lap.split_distance_m == pytest.approx(750, rel=0.02)

    feed(engine, points[len(points) // 2 :])
    automatic = [split for split in engine.splits if not split.manual]
    assert len(automatic) == 1
    assert automatic[0].distance_m == pytest.approx(1000, abs=1)


def test_pace_window_reacts_to_a_change_of_speed() -> None:
    """Smoothed pace tracks the recent window, not the whole run."""
    engine = MetricsEngine(MetricsConfig(pace_window=500))
    engine.start(T0)
    slow = straight_track(2000, step_m=10, pace_s_per_km=400, start=T0)
    feed(engine, slow)
    assert engine.current_pace_s_per_km(slow[-1].timestamp) == pytest.approx(
        400, rel=0.05
    )

    fast = straight_track(
        1000,
        step_m=10,
        pace_s_per_km=240,
        start=slow[-1].timestamp + timedelta(seconds=2.4),
    )
    shifted = [
        TrackPoint(
            timestamp=point.timestamp,
            latitude=slow[-1].latitude + metres_to_dlat(index * 10),
            longitude=START_LON,
            accuracy=5,
        )
        for index, point in enumerate(fast[1:], start=1)
    ]
    feed(engine, shifted)
    assert engine.current_pace_s_per_km(shifted[-1].timestamp) == pytest.approx(
        240, rel=0.05
    )
    # The overall average still remembers the slow start.
    assert engine.average_pace_s_per_km(shifted[-1].timestamp) > 300


def test_personal_record_mark_times() -> None:
    """The 5K mark time is recorded as the run passes it."""
    engine = MetricsEngine()
    engine.start(T0)
    feed(engine, straight_track(6000, step_m=10, pace_s_per_km=300, start=T0))
    assert engine.mark_times["5k"] == pytest.approx(1500, rel=0.02)
    assert "10k" not in engine.mark_times


def test_pause_excludes_elapsed_time() -> None:
    """Paused seconds never count towards elapsed time."""
    engine = MetricsEngine()
    engine.start(T0)
    engine.pause(T0 + timedelta(seconds=60))
    engine.resume(T0 + timedelta(seconds=360))
    assert engine.elapsed_s(T0 + timedelta(seconds=420)) == pytest.approx(120)


def test_elevation_hysteresis_ignores_noise() -> None:
    """Barometric wobble below the hysteresis adds no climb."""
    engine = MetricsEngine(MetricsConfig(elevation_hysteresis=3.0))
    engine.start(T0)
    points = straight_track(1000, step_m=10, start=T0)
    for index, point in enumerate(points):
        point.altitude = 100.0 + (1.5 if index % 2 else -1.5)
        engine.add_point(point)
    assert engine.elevation_gain_m == 0.0


def test_elevation_counts_real_climb() -> None:
    """A steady climb is accumulated."""
    engine = MetricsEngine(MetricsConfig(elevation_hysteresis=3.0))
    engine.start(T0)
    feed(engine, straight_track(1000, step_m=10, start=T0, altitude_profile=100.0))
    assert engine.elevation_gain_m == pytest.approx(100, rel=0.1)


def test_trusted_source_distance_overrides_gps() -> None:
    """With a trusted watch, distance comes from the watch, not the fixes."""
    engine = MetricsEngine(trust_source_distance=True)
    engine.start(T0)
    points = straight_track(1000, step_m=10, start=T0)
    for index, point in enumerate(points):
        # The watch claims twice the distance the phone's fixes imply.
        point.source_distance = index * 20.0
        engine.add_point(point)
    assert engine.distance_m == pytest.approx(2000, rel=0.01)


def test_heart_rate_is_time_sampled() -> None:
    """Heart-rate averages come from explicit vitals samples only."""
    engine = MetricsEngine()
    engine.start(T0)
    feed(engine, straight_track(500, step_m=10, start=T0, heart_rate=200))
    assert engine.average_heart_rate is None  # points carry HR only for the GPX

    for value in (150, 160, 170):
        engine.absorb_vitals(value)
    assert engine.average_heart_rate == 160
    assert engine.max_heart_rate == 170
    assert engine.heart_rate == 170


def test_restore_round_trip_preserves_state() -> None:
    """A restart resumes with the same distance, splits and averages."""
    engine = MetricsEngine()
    engine.start(T0)
    feed(engine, straight_track(3000, step_m=10, start=T0))
    for value in (150, 155, 160):
        engine.absorb_vitals(value)
    snapshot = engine.to_dict()

    restored = MetricsEngine()
    assert restored.restore(snapshot) is True
    assert restored.distance_m == pytest.approx(engine.distance_m)
    assert restored.moving_s == pytest.approx(engine.moving_s)
    assert len(restored.splits) == len(engine.splits)
    assert restored.average_heart_rate == engine.average_heart_rate
    assert restored.mark_times == engine.mark_times

    # And it keeps accumulating from where it left off.
    following = straight_track(
        1000,
        step_m=10,
        start=engine.track[-1].timestamp + timedelta(seconds=3),
    )
    for index, point in enumerate(following[1:], start=1):
        restored.add_point(
            TrackPoint(
                timestamp=point.timestamp,
                latitude=engine.track[-1].latitude + metres_to_dlat(index * 10),
                longitude=START_LON,
                accuracy=5,
            )
        )
    assert restored.distance_m == pytest.approx(4000, rel=0.01)


def test_restore_rejects_garbage() -> None:
    """A corrupt stored run is discarded rather than half-applied."""
    engine = MetricsEngine()
    assert engine.restore({}) is False
    assert engine.restore({"started_at": "not-a-date"}) is False
    assert engine.distance_m == 0.0


def test_stall_detection_resets_on_movement() -> None:
    """The stall clock restarts once the runner moves far enough."""
    engine = MetricsEngine()
    engine.start(T0)
    points = straight_track(200, step_m=10, start=T0)
    feed(engine, points)
    last = points[-1].timestamp
    assert engine.stalled_for(last, stall_distance=20.0) == pytest.approx(0, abs=1)
    assert engine.stalled_for(
        last + timedelta(seconds=400), stall_distance=20.0
    ) == pytest.approx(400, abs=1)


def test_calories_scale_with_distance_and_weight() -> None:
    """The estimate is mass times distance."""
    engine = MetricsEngine(MetricsConfig(weight_kg=70))
    engine.start(T0)
    feed(engine, straight_track(10_000, step_m=20, start=T0))
    assert engine.calories == pytest.approx(725, rel=0.05)


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(None, "--:--"), (0, "--:--"), (312, "5:12"), (65.4, "1:05")],
)
def test_format_pace(seconds: float | None, expected: str) -> None:
    """Pace renders as m:ss."""
    assert format_pace(seconds) == expected


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(None, "--:--"), (59, "0:59"), (125, "2:05"), (3725, "1:02:05")],
)
def test_format_duration(seconds: float | None, expected: str) -> None:
    """Durations render as m:ss or h:mm:ss."""
    assert format_duration(seconds) == expected
