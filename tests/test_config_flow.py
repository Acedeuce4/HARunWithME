"""Tests for the config and options flows."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.run_with_me.const import (
    CONF_FOLLOWER_ENTITIES,
    CONF_GARMIN_ENABLED,
    CONF_HEART_RATE_ENTITY,
    CONF_MAX_GPS_ACCURACY,
    CONF_ROUTES,
    CONF_RUNNER_NAME,
    CONF_TRACKED_ENTITY,
    DOMAIN,
)

from .helpers import out_and_back_coords, write_gpx

TRACKER = "device_tracker.tester_phone"


async def test_full_user_flow(hass: HomeAssistant) -> None:
    """The four-step setup produces an entry with data and options split."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_RUNNER_NAME: "Tester", CONF_TRACKED_ENTITY: TRACKER},
    )
    assert result["step_id"] == "followers"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_FOLLOWER_ENTITIES: ["notify.follower_phone"]}
    )
    assert result["step_id"] == "sources"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HEART_RATE_ENTITY: "sensor.watch_heart_rate"}
    )
    assert result["step_id"] == "garmin"

    with patch(
        "custom_components.run_with_me.async_setup_entry", return_value=True
    ) as mock_setup:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_GARMIN_ENABLED: False}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Tester (RunWithMe)"
    assert result["data"] == {
        CONF_RUNNER_NAME: "Tester",
        CONF_TRACKED_ENTITY: TRACKER,
    }
    assert result["options"][CONF_FOLLOWER_ENTITIES] == ["notify.follower_phone"]
    assert result["options"][CONF_HEART_RATE_ENTITY] == "sensor.watch_heart_rate"
    assert result["options"][CONF_GARMIN_ENABLED] is False
    assert len(mock_setup.mock_calls) == 1


async def test_duplicate_tracked_entity_is_rejected(hass: HomeAssistant) -> None:
    """The same tracked entity cannot be added twice."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=TRACKER,
        data={CONF_RUNNER_NAME: "Tester", CONF_TRACKED_ENTITY: TRACKER},
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_RUNNER_NAME: "Tester again", CONF_TRACKED_ENTITY: TRACKER},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def _setup_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Set up a working entry for options-flow tests."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=TRACKER,
        data={CONF_RUNNER_NAME: "Tester", CONF_TRACKED_ENTITY: TRACKER},
        options={},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_options_tuning_is_saved(hass: HomeAssistant) -> None:
    """Changing a GPS filter threshold applies without reloading the entry."""
    entry = await _setup_entry(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "tuning"}
    )
    assert result["step_id"] == "tuning"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_MAX_GPS_ACCURACY: 15}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_MAX_GPS_ACCURACY] == 15
    assert entry.runtime_data.engine.config.max_accuracy == 15


async def test_options_can_clear_an_optional_sensor(hass: HomeAssistant) -> None:
    """Submitting the sources step with a blank field clears the stored value."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=TRACKER,
        data={CONF_RUNNER_NAME: "Tester", CONF_TRACKED_ENTITY: TRACKER},
        options={CONF_HEART_RATE_ENTITY: "sensor.old_strap"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "sources"}
    )
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert entry.options[CONF_HEART_RATE_ENTITY] is None


async def test_options_route_upload(hass: HomeAssistant, tmp_path: Path) -> None:
    """Uploading a GPX registers a route and copies the file into place."""
    entry = await _setup_entry(hass)

    source = tmp_path / "upload.gpx"
    write_gpx(source, out_and_back_coords(1000, 25), name="Morning loop")

    @contextmanager
    def fake_uploaded_file(hass_arg, file_id):
        yield source

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "routes"}
    )
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "add_route"}
    )
    assert result["step_id"] == "add_route"

    with patch(
        "homeassistant.components.file_upload.process_uploaded_file",
        fake_uploaded_file,
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {"file": "00000000-0000-0000-0000-000000000000"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    routes = entry.options[CONF_ROUTES]
    assert len(routes) == 1
    assert routes[0]["slug"] == "morning_loop"
    # 1 km out and 1 km back.
    assert routes[0]["length_m"] == pytest.approx(2000, rel=0.02)
    assert Path(hass.config.path("run_with_me", "routes", "morning_loop.gpx")).exists()

    # The route becomes selectable and GPX mode can then be armed.
    coordinator = entry.runtime_data
    assert "morning_loop" in coordinator.routes
    select = hass.states.get("select.tester_route")
    assert "morning_loop" in select.attributes["options"]


async def test_options_route_upload_rejects_bad_file(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """An unusable GPX shows a form error instead of storing a broken route."""
    entry = await _setup_entry(hass)
    source = tmp_path / "bad.gpx"
    source.write_text("definitely not gpx", encoding="utf-8")

    @contextmanager
    def fake_uploaded_file(hass_arg, file_id):
        yield source

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "routes"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "add_route"}
    )
    with patch(
        "homeassistant.components.file_upload.process_uploaded_file",
        fake_uploaded_file,
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {"file": "00000000-0000-0000-0000-000000000000"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_gpx"}
    assert CONF_ROUTES not in entry.options


async def test_options_remove_route_aborts_without_routes(hass: HomeAssistant) -> None:
    """Removing routes when none exist aborts cleanly."""
    entry = await _setup_entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "routes"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "remove_route"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_routes"
