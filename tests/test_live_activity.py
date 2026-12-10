"""Tests for the Live Activity / Live Update push."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.run_with_me.const import (
    CONF_LEGACY_NOTIFY_SERVICES,
    CONF_LIVE_ACTIVITY,
    RunStatus,
)
from custom_components.run_with_me.live_activity import (
    CLEAR_MESSAGE,
    LINGER_AFTER_FINISH,
    MIN_UPDATE_INTERVAL,
    activity_tag,
)

from .helpers import straight_track
from .test_coordinator import build_entry, setup_entry

T0 = datetime(2026, 1, 1, 8, 0, 0, tzinfo=UTC)
PHONE = "mobile_app_tester"


def live_entry(**options):
    """A config entry with the live activity enabled and a phone to push to."""
    return build_entry(
        **{
            CONF_LIVE_ACTIVITY: True,
            CONF_LEGACY_NOTIFY_SERVICES: [PHONE],
            **options,
        }
    )


def live_pushes(calls: list) -> list:
    """Only the live-activity pushes.

    A phone listed as a legacy follower also receives the ordinary text
    updates, and those carry no nested data block.
    """
    return [call for call in calls if "data" in call.data]


def fields(call) -> dict:
    """The nested mobile_app data block of a push."""
    return call.data["data"]


async def test_starting_a_run_starts_an_activity(hass: HomeAssistant) -> None:
    """The first push carries the keys the app needs to open an activity."""
    pushes = async_mock_service(hass, "notify", PHONE)
    coordinator = await setup_entry(hass, live_entry())

    await coordinator.async_start_run(mode="distance", target_distance_km=10)
    await hass.async_block_till_done()

    activity = live_pushes(pushes)
    assert len(activity) == 1
    data = fields(activity[0])
    assert data["live_update"] is True
    assert data["tag"] == activity_tag(coordinator.entry.entry_id)
    # The title is fixed for the life of the activity, so it carries the goal.
    assert activity[0].data["title"] == "Tester · 10.0 km"
    assert data["progress"] == 0
    assert data["progress_max"] == 10000
    # The opening push must alert; only updates are quietened.
    assert "silent" not in data
    assert "alert_once" not in data


async def test_a_free_run_has_no_progress_bar(hass: HomeAssistant) -> None:
    """Without a finish line there is nothing to fill a progress bar with."""
    pushes = async_mock_service(hass, "notify", PHONE)
    coordinator = await setup_entry(hass, live_entry())

    await coordinator.async_start_run(mode="free")
    await hass.async_block_till_done()

    activity = live_pushes(pushes)
    data = fields(activity[0])
    assert "progress" not in data
    assert "progress_max" not in data
    assert activity[0].data["title"] == "Tester · Free run"


async def test_nothing_is_pushed_when_the_toggle_is_off(hass: HomeAssistant) -> None:
    """The feature is opt-in; a run with it off pushes nothing."""
    pushes = async_mock_service(hass, "notify", PHONE)
    coordinator = await setup_entry(
        hass, build_entry(**{CONF_LEGACY_NOTIFY_SERVICES: [PHONE]})
    )

    await coordinator.async_start_run(mode="free")
    await coordinator.async_stop_run(reason="test")
    await hass.async_block_till_done()

    assert live_pushes(pushes) == []


async def test_updates_are_sampled_not_forwarded(
    hass: HomeAssistant, freezer
) -> None:
    """A run pushes on a coarse interval, not once per tracked point.

    Apple drops Live Activity pushes that arrive too fast and charges a budget
    for starting activities, so a 5-second tick must not become a 5-second push.
    """
    freezer.move_to(T0)
    pushes = async_mock_service(hass, "notify", PHONE)
    coordinator = await setup_entry(hass, live_entry())

    await coordinator.async_start_run(mode="free")
    await hass.async_block_till_done()
    assert len(live_pushes(pushes)) == 1

    points = straight_track(3000, step_m=20, start=T0)
    for point in points:
        freezer.move_to(point.timestamp)
        coordinator.handle_point(point)
        await hass.async_block_till_done()

    span = (points[-1].timestamp - points[0].timestamp).total_seconds()
    sent = len(live_pushes(pushes))
    # One opening push, then no more than the interval allows, with a little
    # room for the pushes that run events force through.
    assert sent <= span / MIN_UPDATE_INTERVAL + 4
    assert sent < len(points) / 3, "pushing per point would spend the budget"
    assert sent > 1, "the numbers have to move at some point"


async def test_a_forced_update_ignores_the_interval(hass: HomeAssistant) -> None:
    """Run events bypass the throttle; ordinary ticks do not."""
    from custom_components.run_with_me.live_activity import (
        LiveActivityConfig,
        LiveActivityManager,
    )
    from custom_components.run_with_me.models import RunData

    pushes = async_mock_service(hass, "notify", PHONE)
    manager = LiveActivityManager(hass, "Tester", "abc")
    manager.configure(LiveActivityConfig(enabled=True, services=[PHONE]))
    data = RunData()

    await manager.async_start(data)
    await hass.async_block_till_done()
    assert len(pushes) == 1

    await manager.async_update(data)
    await hass.async_block_till_done()
    assert len(pushes) == 1, "a second push inside the interval is dropped"

    await manager.async_update(data, force=True)
    await hass.async_block_till_done()
    assert len(pushes) == 2


async def test_a_waypoint_pushes_the_new_numbers(
    hass: HomeAssistant, freezer
) -> None:
    """Crossing a kilometre mark updates the card with that milestone."""
    freezer.move_to(T0)
    pushes = async_mock_service(hass, "notify", PHONE)
    coordinator = await setup_entry(hass, live_entry())

    await coordinator.async_start_run(mode="distance", target_distance_km=2)
    await hass.async_block_till_done()
    before = len(live_pushes(pushes))

    # One long jump straight past the 1 km waypoint, so no tick can intervene.
    for point in straight_track(1100, step_m=550, start=T0):
        freezer.move_to(point.timestamp)
        coordinator.handle_point(point)
    await hass.async_block_till_done()

    activity = live_pushes(pushes)
    assert len(activity) > before
    data = fields(activity[-1])
    assert data["progress"] >= 1000
    assert data["progress_max"] == 2000


async def test_pausing_shows_up_immediately(hass: HomeAssistant, freezer) -> None:
    """A pause is worth a push of its own, not a wait for the interval."""
    freezer.move_to(T0)
    pushes = async_mock_service(hass, "notify", PHONE)
    coordinator = await setup_entry(hass, live_entry())

    await coordinator.async_start_run(mode="free")
    await hass.async_block_till_done()
    before = len(live_pushes(pushes))

    await coordinator.async_pause_run()
    await hass.async_block_till_done()

    activity = live_pushes(pushes)
    assert len(activity) == before + 1
    assert "Paused" in activity[-1].data["message"]
    assert fields(activity[-1])["critical_text"] == "Paused"


async def test_finishing_shows_totals_then_clears(
    hass: HomeAssistant, freezer
) -> None:
    """The finished run lingers to be read, then the activity is taken down."""
    freezer.move_to(T0)
    pushes = async_mock_service(hass, "notify", PHONE)
    coordinator = await setup_entry(hass, live_entry())

    await coordinator.async_start_run(mode="free")
    for point in straight_track(600, step_m=20, start=T0):
        freezer.move_to(point.timestamp)
        coordinator.handle_point(point)
    await coordinator.async_stop_run(reason="test")
    await hass.async_block_till_done()

    final = live_pushes(pushes)[-1]
    assert "Finished" in final.data["message"]
    assert fields(final)["critical_text"].startswith("Avg")
    assert CLEAR_MESSAGE not in [call.data["message"] for call in pushes]

    freezer.move_to(
        coordinator.data.finished_at + timedelta(seconds=LINGER_AFTER_FINISH + 5)
    )
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    cleared = live_pushes(pushes)[-1]
    assert cleared.data["message"] == CLEAR_MESSAGE
    assert fields(cleared)["tag"] == activity_tag(coordinator.entry.entry_id)


async def test_turning_the_switch_off_mid_run_clears_the_activity(
    hass: HomeAssistant,
) -> None:
    """Switching off takes the card down rather than freezing it mid-run."""
    pushes = async_mock_service(hass, "notify", PHONE)
    coordinator = await setup_entry(hass, live_entry())

    await coordinator.async_start_run(mode="free")
    await hass.async_block_till_done()

    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": "switch.tester_live_activity"},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert live_pushes(pushes)[-1].data["message"] == CLEAR_MESSAGE
    assert coordinator.live_activity.active is False
    assert coordinator.data.status is RunStatus.ACTIVE, "the run itself keeps going"


async def test_turning_the_switch_on_mid_run_picks_the_run_up(
    hass: HomeAssistant,
) -> None:
    """Switching on during a run starts the activity there and then."""
    pushes = async_mock_service(hass, "notify", PHONE)
    coordinator = await setup_entry(
        hass, build_entry(**{CONF_LEGACY_NOTIFY_SERVICES: [PHONE]})
    )

    await coordinator.async_start_run(mode="free")
    await hass.async_block_till_done()
    assert live_pushes(pushes) == []

    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": "switch.tester_live_activity"},
        blocking=True,
    )
    await hass.async_block_till_done()

    activity = live_pushes(pushes)
    assert len(activity) == 1
    assert fields(activity[0])["live_update"] is True


async def test_the_switch_is_unavailable_without_a_phone_to_push_to(
    hass: HomeAssistant,
) -> None:
    """Notify entities cannot carry the payload, so a legacy service is needed."""
    await setup_entry(hass, build_entry())

    state = hass.states.get("switch.tester_live_activity")
    assert state is not None
    assert state.state == "unavailable"


async def test_the_runners_own_phone_also_gets_the_activity(
    hass: HomeAssistant,
) -> None:
    """The Companion service configured for high accuracy is a push target too."""
    from custom_components.run_with_me.const import CONF_HIGH_ACCURACY_SERVICE

    runner_phone = "mobile_app_runner"
    pushes = async_mock_service(hass, "notify", runner_phone)
    coordinator = await setup_entry(
        hass,
        build_entry(
            **{
                CONF_LIVE_ACTIVITY: True,
                CONF_HIGH_ACCURACY_SERVICE: f"notify.{runner_phone}",
            }
        ),
    )

    await coordinator.async_start_run(mode="free")
    await hass.async_block_till_done()

    activity = live_pushes(pushes)
    assert len(activity) == 1
    assert fields(activity[0])["live_update"] is True


def test_the_tag_fits_the_apps_limits() -> None:
    """The app allows word characters and hyphens, up to 64 of them."""
    tag = activity_tag("0123456789abcdef0123456789abcdef")
    assert len(tag) <= 64
    assert tag.replace("_", "").replace("-", "").isalnum()


def test_the_update_interval_is_coarse_enough_for_apple() -> None:
    """A guard on the throttle: per-second pushes get dropped and burn budget."""
    assert MIN_UPDATE_INTERVAL >= 5.0


async def test_a_missing_target_service_is_reported(
    hass: HomeAssistant, caplog
) -> None:
    """A service name that does not exist is logged, not silently dropped.

    A typo in the Companion app service name is indistinguishable from the
    feature being broken unless it says so.
    """
    coordinator = await setup_entry(
        hass,
        build_entry(
            **{
                CONF_LIVE_ACTIVITY: True,
                CONF_LEGACY_NOTIFY_SERVICES: ["mobile_app_typo"],
            }
        ),
    )

    await coordinator.async_start_run(mode="free")
    await hass.async_block_till_done()

    assert "notify.mobile_app_typo does not exist" in caplog.text
