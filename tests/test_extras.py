"""Tests for the route thumbnail, the GPX replay service and notify fan-out."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import async_mock_service

from custom_components.run_with_me.const import (
    CONF_LEGACY_NOTIFY_SERVICES,
    CONF_NOTIFY_RUNNER,
    CONF_RUNNER_NOTIFY_ENTITY,
    DOMAIN,
    RunStatus,
)
from custom_components.run_with_me.image import render_track_png

from .helpers import START_LAT, START_LON, metres_to_dlat, out_and_back_coords, write_gpx
from .test_coordinator import FOLLOWER, build_entry, setup_entry

T0 = datetime(2026, 1, 1, 8, 0, 0, tzinfo=UTC)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def test_render_track_png_produces_a_png() -> None:
    """A track renders to a transparent PNG of the expected size."""
    track = [(START_LAT + metres_to_dlat(i * 50), START_LON) for i in range(40)]
    data = render_track_png(track)

    assert data is not None
    assert data.startswith(PNG_MAGIC)

    from io import BytesIO

    from PIL import Image

    image = Image.open(BytesIO(data))
    assert image.size == (512, 512)
    assert image.mode == "RGBA"
    # Transparent background, with the trace drawn on top.
    assert image.getpixel((0, 0))[3] == 0
    assert any(pixel[3] > 0 for pixel in image.getdata())


@pytest.mark.parametrize("track", [[], [(50.0, 4.0)], [(50.0, 4.0), (50.0, 4.0)]])
def test_render_track_png_declines_degenerate_tracks(track: list) -> None:
    """Too few points, or a zero-span track, render nothing rather than crash."""
    assert render_track_png(track) is None


async def test_route_thumbnail_appears_after_a_run(
    hass: HomeAssistant, freezer
) -> None:
    """The image entity serves the last run's route once it finishes."""
    from .helpers import straight_track

    freezer.move_to(T0)
    coordinator = await setup_entry(hass, build_entry())
    await coordinator.async_start_run(mode="free")
    for point in straight_track(800, step_m=20, start=T0):
        freezer.move_to(point.timestamp)
        coordinator.handle_point(point)
    await coordinator.async_stop_run(reason="test")
    await hass.async_block_till_done()

    state = hass.states.get("image.tester_last_route")
    assert state is not None

    entity = next(
        candidate
        for candidate in hass.data["entity_components"]["image"].entities
        if candidate.entity_id == "image.tester_last_route"
    )
    png = await entity.async_image()
    assert png is not None
    assert png.startswith(PNG_MAGIC)


async def test_replay_gpx_service_runs_a_whole_run(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """Replaying a GPX starts, tracks and finishes a run on its own."""
    gpx = tmp_path / "replay.gpx"
    write_gpx(gpx, out_and_back_coords(1000, 25), name="Replay route")
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    notifications = async_mock_service(hass, "notify", "send_message")
    coordinator = await setup_entry(hass, build_entry())

    await hass.services.async_call(
        DOMAIN,
        "replay_gpx",
        {
            "config_entry_id": coordinator.entry.entry_id,
            "path": str(gpx),
            "speed_multiplier": 200,
            "inject_heart_rate": True,
        },
        blocking=True,
    )
    # The replay runs as a background task; let it finish.
    await hass.async_block_till_done()
    for _ in range(40):
        if coordinator.data.status is RunStatus.FINISHED:
            break
        await hass.async_block_till_done()

    assert coordinator.data.status is RunStatus.FINISHED
    summary = coordinator.data.last_summary
    assert summary is not None
    # 1 km out and 1 km back.
    assert summary.distance_m == pytest.approx(2000, rel=0.05)
    assert summary.avg_heart_rate is not None
    assert 130 < summary.avg_heart_rate < 170
    assert summary.gpx_path is not None
    assert Path(summary.gpx_path).exists()
    assert len(summary.splits) == 1  # one completed kilometre
    assert any("Finished" in call.data["message"] for call in notifications)


async def test_replay_gpx_rejects_a_path_outside_the_allowlist(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """A path the user has not allowlisted is refused."""
    from homeassistant.exceptions import ServiceValidationError

    gpx = tmp_path / "replay.gpx"
    write_gpx(gpx, out_and_back_coords(200, 25))
    hass.config.allowlist_external_dirs = set()
    coordinator = await setup_entry(hass, build_entry())

    with pytest.raises(ServiceValidationError, match="allowlist_external_dirs"):
        await hass.services.async_call(
            DOMAIN,
            "replay_gpx",
            {"config_entry_id": coordinator.entry.entry_id, "path": str(gpx)},
            blocking=True,
        )
    assert coordinator.data.status is RunStatus.IDLE


async def test_replay_gpx_takes_a_relative_path_without_any_allowlist(
    hass: HomeAssistant,
) -> None:
    """A path relative to config/run_with_me/ needs no configuration.yaml entry.

    This is the everyday case: replay a route that import_route already put in
    config/run_with_me/routes/, naming it the way the route list does.
    """
    routes = Path(hass.config.path("run_with_me", "routes"))
    routes.mkdir(parents=True, exist_ok=True)
    write_gpx(routes / "loop.gpx", out_and_back_coords(1000, 25), name="Loop")
    hass.config.allowlist_external_dirs = set()

    coordinator = await setup_entry(hass, build_entry())
    await hass.services.async_call(
        DOMAIN,
        "replay_gpx",
        {
            "config_entry_id": coordinator.entry.entry_id,
            "path": "routes/loop.gpx",
            "speed_multiplier": 200,
            "inject_heart_rate": False,
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    for _ in range(40):
        if coordinator.data.status is RunStatus.FINISHED:
            break
        await hass.async_block_till_done()

    assert coordinator.data.status is RunStatus.FINISHED
    assert coordinator.data.last_summary is not None
    assert coordinator.data.last_summary.distance_m == pytest.approx(2000, rel=0.05)


@pytest.mark.parametrize(
    "path",
    [
        "../configuration.yaml",  # climbs out with ".."
        "routes/../../secrets.yaml",  # climbs out mid-path
    ],
)
async def test_relative_paths_cannot_climb_out_of_the_data_directory(
    hass: HomeAssistant, path: str
) -> None:
    """A relative path is confined to config/run_with_me/, traversal included."""
    from homeassistant.exceptions import ServiceValidationError

    hass.config.allowlist_external_dirs = set()
    coordinator = await setup_entry(hass, build_entry())

    with pytest.raises(ServiceValidationError, match="out of bounds"):
        await hass.services.async_call(
            DOMAIN,
            "replay_gpx",
            {"config_entry_id": coordinator.entry.entry_id, "path": path},
            blocking=True,
        )
    assert coordinator.data.status is RunStatus.IDLE


async def test_legacy_notify_services_also_receive_updates(
    hass: HomeAssistant,
) -> None:
    """Phones without a notify entity still get updates, via the old action."""
    legacy = async_mock_service(hass, "notify", "mobile_app_old_phone")
    entities = async_mock_service(hass, "notify", "send_message")

    coordinator = await setup_entry(
        hass,
        build_entry(**{CONF_LEGACY_NOTIFY_SERVICES: ["notify.mobile_app_old_phone"]}),
    )
    await coordinator.async_start_run(mode="free")
    await hass.async_block_till_done()

    assert len(legacy) == 1
    assert "Run started" in legacy[0].data["message"]
    assert legacy[0].data["title"] == "🏃 Tester"
    # The entity-based target was used too, in the same call.
    assert len(entities) == 1
    assert entities[0].data["entity_id"] == [FOLLOWER]


async def test_runner_can_be_notified_separately(hass: HomeAssistant) -> None:
    """The runner's own notify entity is included, and can be turned off."""
    calls = async_mock_service(hass, "notify", "send_message")
    coordinator = await setup_entry(
        hass,
        build_entry(
            **{
                CONF_RUNNER_NOTIFY_ENTITY: "notify.tester_phone",
                CONF_NOTIFY_RUNNER: True,
            }
        ),
    )
    await coordinator.async_start_run(mode="free")
    await hass.async_block_till_done()

    assert calls[0].data["entity_id"] == [FOLLOWER, "notify.tester_phone"]
