"""Instance-backed tests: run lifecycle, notifications, restart recovery."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.const import (
    ATTR_GPS_ACCURACY,
    ATTR_LATITUDE,
    ATTR_LONGITUDE,
)
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.run_with_me.const import (
    CONF_FOLLOWER_ENTITIES,
    CONF_STALL_TIMEOUT,
    CONF_TRACKED_ENTITY,
    DOMAIN,
    EVENT_RUN_FINISHED,
    EVENT_RUN_WAYPOINT,
    RunStatus,
)

from .helpers import START_LAT, START_LON, metres_to_dlat, straight_track

T0 = datetime(2026, 1, 1, 8, 0, 0, tzinfo=UTC)
TRACKER = "device_tracker.tester_phone"
FOLLOWER = "notify.follower_phone"


def build_entry(**options) -> MockConfigEntry:
    """Create a config entry for the test runner."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Tester (RunWithMe)",
        unique_id=TRACKER,
        data={"runner_name": "Tester", CONF_TRACKED_ENTITY: TRACKER},
        options={CONF_FOLLOWER_ENTITIES: [FOLLOWER], **options},
    )


async def setup_entry(hass: HomeAssistant, entry: MockConfigEntry):
    """Add and set up an entry, returning its coordinator."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry.runtime_data


async def test_entities_are_created(hass: HomeAssistant) -> None:
    """Setting up an entry exposes the core entities."""
    await setup_entry(hass, build_entry())

    for entity_id in (
        "sensor.tester_status",
        "sensor.tester_distance",
        "sensor.tester_pace",
        "sensor.tester_eta",
        "binary_sensor.tester_run_active",
        "button.tester_start_run",
        "select.tester_run_mode",
        "number.tester_target_distance",
        "switch.tester_notify_followers",
        "device_tracker.tester_position",
    ):
        assert hass.states.get(entity_id) is not None, entity_id

    assert hass.states.get("sensor.tester_status").state == RunStatus.IDLE.value


async def test_distance_run_completes_and_notifies(
    hass: HomeAssistant, freezer
) -> None:
    """A 2 km target run reports distance, fires waypoints and auto-finishes."""
    freezer.move_to(T0)
    notifications = async_mock_service(hass, "notify", "send_message")
    waypoints: list = []
    finished: list = []
    hass.bus.async_listen(EVENT_RUN_WAYPOINT, lambda event: waypoints.append(event.data))
    hass.bus.async_listen(EVENT_RUN_FINISHED, lambda event: finished.append(event.data))

    coordinator = await setup_entry(hass, build_entry())
    await coordinator.async_start_run(mode="distance", target_distance_km=2.0)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.tester_status").state == RunStatus.ACTIVE.value

    # Overshoot a little: the target is only "reached" once the measured
    # distance actually passes it, which is the behaviour a runner expects.
    points = straight_track(2060, step_m=20, pace_s_per_km=300, start=T0)
    for point in points:
        freezer.move_to(point.timestamp)
        coordinator.handle_point(point)
    await hass.async_block_till_done()

    distance = hass.states.get("sensor.tester_distance")
    assert 2.0 <= float(distance.state) < 2.1

    # One waypoint at the 1 km halfway mark, and no duplicates.
    assert len(waypoints) == 1
    assert waypoints[0]["distance_m"] == pytest.approx(1000, abs=1)
    assert waypoints[0]["kind"] == "halfway"

    # Crossing the target finishes the run on that point, without waiting for
    # the next tick.
    assert hass.states.get("sensor.tester_status").state == RunStatus.FINISHED.value
    assert len(finished) == 1
    assert finished[0]["reason"] == "target_reached"
    assert finished[0]["gpx_path"].endswith(".gpx")

    # Start, waypoint and finish messages all went to the follower.
    assert len(notifications) == 3
    assert all(call.data["entity_id"] == [FOLLOWER] for call in notifications)
    assert "Finished" in notifications[-1].data["message"]
    assert "Avg pace" in notifications[-1].data["message"]


async def test_eta_is_published_during_a_run(hass: HomeAssistant, freezer) -> None:
    """ETA and remaining distance appear once a pace is established."""
    freezer.move_to(T0)
    coordinator = await setup_entry(hass, build_entry())
    await coordinator.async_start_run(mode="distance", target_distance_km=5.0)

    for point in straight_track(1000, step_m=20, pace_s_per_km=300, start=T0):
        freezer.move_to(point.timestamp)
        coordinator.handle_point(point)
    await hass.async_block_till_done()

    remaining = hass.states.get("sensor.tester_remaining_distance")
    assert float(remaining.state) == pytest.approx(4.0, rel=0.03)

    eta = hass.states.get("sensor.tester_eta")
    assert eta.state not in ("unknown", "unavailable")
    # 4 km left at 5:00/km is 20 minutes away.
    expected = datetime.fromisoformat(eta.state) - freezer.time_to_freeze.replace(
        tzinfo=UTC
    )
    assert expected.total_seconds() == pytest.approx(1200, rel=0.1)

    pace = hass.states.get("sensor.tester_pace")
    assert float(pace.state) == pytest.approx(300, rel=0.05)
    assert pace.attributes["formatted"] == "5:00 /km"


async def test_restart_resumes_the_run(hass: HomeAssistant, freezer) -> None:
    """Unloading mid-run and setting up again keeps distance and splits."""
    freezer.move_to(T0)
    coordinator = await setup_entry(hass, build_entry())
    entry = coordinator.entry
    await coordinator.async_start_run(mode="free")

    points = straight_track(2500, step_m=20, pace_s_per_km=300, start=T0)
    for point in points:
        freezer.move_to(point.timestamp)
        coordinator.handle_point(point)
    await hass.async_block_till_done()
    distance_before = coordinator.data.distance_m
    splits_before = len(coordinator.data.splits)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    resumed = entry.runtime_data
    assert resumed.data.status is RunStatus.ACTIVE
    assert resumed.data.distance_m == pytest.approx(distance_before)
    assert len(resumed.data.splits) == splits_before

    # And it keeps counting from there.
    following = straight_track(
        500, step_m=20, start=points[-1].timestamp + timedelta(seconds=6)
    )
    for index, point in enumerate(following[1:], start=1):
        freezer.move_to(point.timestamp)
        resumed.handle_point(
            type(point)(
                timestamp=point.timestamp,
                latitude=points[-1].latitude + metres_to_dlat(index * 20),
                longitude=START_LON,
                accuracy=5,
            )
        )
    await hass.async_block_till_done()
    assert resumed.data.distance_m == pytest.approx(3000, rel=0.02)


async def test_pause_excludes_time_and_blocks_distance(
    hass: HomeAssistant, freezer
) -> None:
    """A paused run stops accumulating entirely."""
    freezer.move_to(T0)
    coordinator = await setup_entry(hass, build_entry())
    await coordinator.async_start_run(mode="free")

    points = straight_track(1000, step_m=20, start=T0)
    for point in points:
        freezer.move_to(point.timestamp)
        coordinator.handle_point(point)
    await hass.async_block_till_done()

    freezer.move_to(points[-1].timestamp)
    await coordinator.async_pause_run()
    assert coordinator.data.status is RunStatus.PAUSED
    distance_at_pause = coordinator.data.distance_m

    # Points arriving while paused are ignored.
    paused_points = straight_track(
        500, step_m=20, start=points[-1].timestamp + timedelta(seconds=10)
    )
    for point in paused_points:
        freezer.move_to(point.timestamp)
        coordinator.handle_point(point)
    assert coordinator.data.distance_m == pytest.approx(distance_at_pause)

    freezer.move_to(paused_points[-1].timestamp)
    await coordinator.async_resume_run()
    assert coordinator.data.status is RunStatus.ACTIVE
    # The paused window is excluded from elapsed time.
    assert coordinator.data.elapsed_s == pytest.approx(300, abs=5)


async def test_stall_alert_fires_once(hass: HomeAssistant, freezer) -> None:
    """Followers get exactly one no-movement alert, not one per tick."""
    freezer.move_to(T0)
    notifications = async_mock_service(hass, "notify", "send_message")
    coordinator = await setup_entry(hass, build_entry(**{CONF_STALL_TIMEOUT: 120}))
    await coordinator.async_start_run(mode="free")

    points = straight_track(400, step_m=20, start=T0)
    for point in points:
        freezer.move_to(point.timestamp)
        coordinator.handle_point(point)
    await hass.async_block_till_done()
    before = len(notifications)

    for minutes in (3, 4, 5):
        freezer.move_to(points[-1].timestamp + timedelta(minutes=minutes))
        async_fire_time_changed(hass, fire_all=True)
        await hass.async_block_till_done()

    assert coordinator.data.stalled is True
    assert hass.states.get("binary_sensor.tester_stalled").state == "on"
    stall_messages = [
        call
        for call in notifications[before:]
        if "No movement" in call.data["message"]
    ]
    assert len(stall_messages) == 1


async def test_companion_source_translates_tracker_states(
    hass: HomeAssistant, freezer
) -> None:
    """Position updates on the tracked entity become run distance."""
    freezer.move_to(T0)
    coordinator = await setup_entry(hass, build_entry())
    await coordinator.async_start_run(mode="free")

    for index in range(26):
        freezer.move_to(T0 + timedelta(seconds=index * 6))
        hass.states.async_set(
            TRACKER,
            "not_home",
            {
                ATTR_LATITUDE: START_LAT + metres_to_dlat(index * 20),
                ATTR_LONGITUDE: START_LON,
                ATTR_GPS_ACCURACY: 6,
                "altitude": 50,
            },
        )
        await hass.async_block_till_done()

    assert coordinator.data.distance_m == pytest.approx(500, rel=0.05)
    tracker = hass.states.get("device_tracker.tester_position")
    assert tracker.attributes["latitude"] == pytest.approx(
        START_LAT + metres_to_dlat(500), abs=1e-5
    )


def _set_tracker(hass: HomeAssistant, offset_m: float, accuracy: float = 6) -> None:
    """Report the tracked phone at ``offset_m`` north of the start."""
    hass.states.async_set(
        TRACKER,
        "not_home",
        {
            ATTR_LATITUDE: START_LAT + metres_to_dlat(offset_m),
            ATTR_LONGITUDE: START_LON,
            ATTR_GPS_ACCURACY: accuracy,
        },
    )


async def test_position_is_known_before_any_run_starts(hass: HomeAssistant) -> None:
    """The tracker is seeded from the phone's current position at setup.

    Otherwise it reads "unknown" from startup until the phone next moves, which
    can be hours, and the map card has nothing to draw.
    """
    _set_tracker(hass, 0)
    await hass.async_block_till_done()

    coordinator = await setup_entry(hass, build_entry())

    assert coordinator.data.status is RunStatus.IDLE
    tracker = hass.states.get("device_tracker.tester_position")
    assert tracker.attributes["latitude"] == pytest.approx(START_LAT, abs=1e-5)
    assert tracker.attributes["longitude"] == pytest.approx(START_LON, abs=1e-5)


async def test_position_keeps_updating_between_runs(hass: HomeAssistant) -> None:
    """Idle position updates are mirrored without counting as distance."""
    coordinator = await setup_entry(hass, build_entry())

    _set_tracker(hass, 300)
    await hass.async_block_till_done()

    tracker = hass.states.get("device_tracker.tester_position")
    assert tracker.attributes["latitude"] == pytest.approx(
        START_LAT + metres_to_dlat(300), abs=1e-5
    )
    # Walking around before a run must not accumulate into the next one.
    assert coordinator.data.distance_m == 0.0
    assert coordinator.data.status is RunStatus.IDLE


async def test_filtered_position_wins_during_a_run(
    hass: HomeAssistant, freezer
) -> None:
    """A rejected sample does not move the mirror while a run is going.

    The mirror exists to give the map a clean trail, so during a run it must
    follow the filtered track rather than every raw fix.
    """
    freezer.move_to(T0)
    coordinator = await setup_entry(hass, build_entry())
    _set_tracker(hass, 0)
    await hass.async_block_till_done()
    await coordinator.async_start_run(mode="free")

    freezer.move_to(T0 + timedelta(seconds=6))
    _set_tracker(hass, 100)
    await hass.async_block_till_done()

    # A 400 m jump in one second: impossible on foot, so the engine rejects it.
    freezer.move_to(T0 + timedelta(seconds=7))
    _set_tracker(hass, 500)
    await hass.async_block_till_done()

    assert coordinator.data.latitude == pytest.approx(
        START_LAT + metres_to_dlat(100), abs=1e-5
    )


async def test_notifications_can_be_muted(hass: HomeAssistant, freezer) -> None:
    """The notify switch silences follower updates."""
    freezer.move_to(T0)
    notifications = async_mock_service(hass, "notify", "send_message")
    coordinator = await setup_entry(hass, build_entry())

    coordinator.set_notify_enabled(False)
    await coordinator.async_start_run(mode="free")
    await hass.async_block_till_done()
    assert notifications == []

    coordinator.set_notify_enabled(True)
    await coordinator.async_stop_run(reason="test")
    await hass.async_block_till_done()
    assert len(notifications) == 1


async def test_history_and_records_accumulate(hass: HomeAssistant, freezer) -> None:
    """A finished run lands in history and sets the personal records."""
    freezer.move_to(T0)
    coordinator = await setup_entry(hass, build_entry())
    await coordinator.async_start_run(mode="free")

    points = straight_track(5200, step_m=20, pace_s_per_km=300, start=T0)
    for point in points:
        freezer.move_to(point.timestamp)
        coordinator.handle_point(point)
    freezer.move_to(points[-1].timestamp)
    summary = await coordinator.async_stop_run(reason="test")
    await hass.async_block_till_done()

    assert summary is not None
    assert summary.time_to_5k_s == pytest.approx(1500, rel=0.03)
    assert coordinator.data.history.total_runs == 1
    assert coordinator.data.history.runs_this_week == 1

    pr_5k = hass.states.get("sensor.tester_personal_record_5k")
    assert float(pr_5k.state) == pytest.approx(1500, rel=0.03)
    longest = float(hass.states.get("sensor.tester_longest_run").state)
    assert longest == pytest.approx(5.2, rel=0.02)


async def test_garmin_activity_start_event_starts_a_run(hass: HomeAssistant) -> None:
    """The watch's start button, arriving as a LiveTrack event, starts a run."""
    from custom_components.run_with_me.const import (
        CONF_GARMIN_ENABLED,
        CONF_WATCH_AUTO_START,
        GARMIN_EVENT_POINT,
        GARMIN_EVENT_STARTED,
    )

    coordinator = await setup_entry(
        hass,
        build_entry(**{CONF_GARMIN_ENABLED: True, CONF_WATCH_AUTO_START: True}),
    )
    assert "garmin" in coordinator.data.active_sources

    hass.bus.async_fire(GARMIN_EVENT_STARTED, {"activity_type": "running"})
    await hass.async_block_till_done()
    assert coordinator.data.status is RunStatus.ACTIVE

    hass.bus.async_fire(
        GARMIN_EVENT_POINT,
        {
            "latitude": START_LAT,
            "longitude": START_LON,
            "heartrate": 152,
            "distance_km": 0.0,
            "speed_kmh": 12.0,
        },
    )
    await hass.async_block_till_done()
    assert coordinator.data.heart_rate == 152


async def test_garmin_events_are_filtered_by_person(hass: HomeAssistant) -> None:
    """With several people tracked, only this runner's events count.

    The monitor identifies the subject with person_id and person_name, and the
    configured prefix is the entity prefix — usually a first name against the
    event's full name — so a leading-word match has to count.
    """
    from custom_components.run_with_me.const import (
        CONF_GARMIN_ENABLED,
        CONF_GARMIN_PREFIX,
        CONF_WATCH_AUTO_START,
        GARMIN_EVENT_STARTED,
    )

    coordinator = await setup_entry(
        hass,
        build_entry(
            **{
                CONF_GARMIN_ENABLED: True,
                CONF_WATCH_AUTO_START: True,
                CONF_GARMIN_PREFIX: "michiel",
            }
        ),
    )

    hass.bus.async_fire(
        GARMIN_EVENT_STARTED,
        {"person_id": "sofie", "person_name": "Sofie Janssens"},
    )
    await hass.async_block_till_done()
    assert coordinator.data.status is RunStatus.IDLE, "someone else's run"

    hass.bus.async_fire(
        GARMIN_EVENT_STARTED,
        {"person_id": "michiel_w", "person_name": "Michiel Wouters"},
    )
    await hass.async_block_till_done()
    assert coordinator.data.status is RunStatus.ACTIVE


async def test_garmin_events_without_an_identity_still_count(
    hass: HomeAssistant,
) -> None:
    """A payload that says nothing about who it is for is not dropped.

    The event shape is not a published contract, and the single-person setup
    is the common one; refusing an unlabelled event would break it.
    """
    from custom_components.run_with_me.const import (
        CONF_GARMIN_ENABLED,
        CONF_GARMIN_PREFIX,
        CONF_WATCH_AUTO_START,
        GARMIN_EVENT_STARTED,
    )

    coordinator = await setup_entry(
        hass,
        build_entry(
            **{
                CONF_GARMIN_ENABLED: True,
                CONF_WATCH_AUTO_START: True,
                CONF_GARMIN_PREFIX: "michiel",
            }
        ),
    )

    hass.bus.async_fire(GARMIN_EVENT_STARTED, {"activity_type": "running"})
    await hass.async_block_till_done()
    assert coordinator.data.status is RunStatus.ACTIVE
