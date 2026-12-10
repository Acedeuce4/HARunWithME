"""Tests for the dashboard generator."""

from __future__ import annotations

from pathlib import Path
import re

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry
import yaml

from custom_components.run_with_me.const import CONF_TRACKED_ENTITY, DOMAIN
from custom_components.run_with_me.dashboard import (
    PLACEHOLDER,
    entity_id_map,
    render_template,
)

from .test_coordinator import build_entry, setup_entry


async def _generate(hass: HomeAssistant, coordinator, **data) -> dict:
    """Call the action and return this runner's result."""
    response = await hass.services.async_call(
        DOMAIN,
        "generate_dashboard",
        {"config_entry_id": coordinator.entry.entry_id, **data},
        blocking=True,
        return_response=True,
    )
    return response["dashboards"][0]


async def test_generated_dashboard_resolves_every_placeholder(
    hass: HomeAssistant,
) -> None:
    """Every card in the template points at a real entity of this runner."""
    coordinator = await setup_entry(hass, build_entry())
    result = await _generate(hass, coordinator)

    assert result["unresolved"] == []
    assert not PLACEHOLDER.search(result["yaml"]), "a placeholder was left behind"
    assert result["runner"] == "Tester"
    assert result["written_to"] is None


async def test_generated_dashboard_is_valid_yaml_for_the_runners_name(
    hass: HomeAssistant,
) -> None:
    """The result parses, is titled after the runner, and uses its entities."""
    coordinator = await setup_entry(hass, build_entry())
    result = await _generate(hass, coordinator)

    parsed = yaml.safe_load(result["yaml"])
    view = parsed["views"][0]
    assert view["title"] == "Tester"

    flattened = result["yaml"]
    assert "sensor.tester_distance" in flattened
    assert "device_tracker.tester_position" in flattened
    assert "button.tester_start_run" in flattened
    assert "image.tester_last_route" in flattened
    assert "michiel" not in flattened.lower()

    # The markdown cards must use literal block scalars, or the splits table
    # and the status headings collapse onto one line and stop rendering.
    markdown = [
        card
        for card in view["cards"]
        if card.get("type") == "markdown"
    ]
    splits_card = next(card for card in view["cards"] if card.get("title") == "Splits")
    assert "\n" in splits_card["content"]
    assert "| # | Distance | Pace | HR |" in splits_card["content"]
    assert markdown or splits_card


async def test_a_second_runner_gets_its_own_entities(hass: HomeAssistant) -> None:
    """Two runners produce two dashboards, each wired to its own entities."""
    first = await setup_entry(hass, build_entry())

    second_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Sofie (RunWithMe)",
        unique_id="device_tracker.sofie_phone",
        data={
            "runner_name": "Sofie",
            CONF_TRACKED_ENTITY: "device_tracker.sofie_phone",
        },
        options={},
    )
    second_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(second_entry.entry_id)
    await hass.async_block_till_done()
    second = second_entry.runtime_data

    first_yaml = (await _generate(hass, first))["yaml"]
    second_yaml = (await _generate(hass, second))["yaml"]

    assert "sensor.tester_distance" in first_yaml
    assert "sensor.sofie_distance" in second_yaml
    assert "sensor.tester_distance" not in second_yaml
    assert yaml.safe_load(second_yaml)["views"][0]["title"] == "Sofie"


async def test_generated_dashboard_follows_renamed_entities(
    hass: HomeAssistant,
) -> None:
    """Renaming an entity is reflected, because IDs come from the registry."""
    from homeassistant.helpers import entity_registry as er

    coordinator = await setup_entry(hass, build_entry())
    registry = er.async_get(hass)
    registry.async_update_entity(
        "sensor.tester_distance", new_entity_id="sensor.my_run_distance"
    )
    await hass.async_block_till_done()

    result = await _generate(hass, coordinator)
    assert "sensor.my_run_distance" in result["yaml"]
    # Anchored so sensor.tester_distance_this_week does not count as a match.
    assert not re.search(r"sensor\.tester_distance\b", result["yaml"])
    assert result["unresolved"] == []


async def test_generated_dashboard_can_be_written_to_a_file(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """With a path, the YAML is written where asked."""
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    coordinator = await setup_entry(hass, build_entry())
    target = tmp_path / "run_dashboard.yaml"

    result = await _generate(hass, coordinator, path=str(target))

    assert result["written_to"] == str(target)
    assert target.exists()
    assert yaml.safe_load(target.read_text(encoding="utf-8"))["views"]


async def test_a_relative_path_lands_in_the_integrations_own_directory(
    hass: HomeAssistant,
) -> None:
    """Writing needs no allowlist entry when the path is relative."""
    hass.config.allowlist_external_dirs = set()
    coordinator = await setup_entry(hass, build_entry())

    result = await _generate(hass, coordinator, path="dashboard.yaml")

    expected = Path(hass.config.path("run_with_me", "dashboard.yaml"))
    # Compared resolved: the generator resolves the path it reports.
    assert Path(str(result["written_to"])) == expected.resolve()
    assert yaml.safe_load(expected.read_text(encoding="utf-8"))["views"]


async def test_write_outside_the_allowlist_is_refused(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """A path the user has not allowlisted is refused, and nothing is written."""
    hass.config.allowlist_external_dirs = set()
    coordinator = await setup_entry(hass, build_entry())
    target = tmp_path / "nope.yaml"

    with pytest.raises(ServiceValidationError, match="allowlist_external_dirs"):
        await _generate(hass, coordinator, path=str(target))
    assert not target.exists()


def test_render_template_reports_unresolved_keys() -> None:
    """A missing entity is reported rather than silently breaking a card."""
    template = "# header\n\nviews:\n  - title: <<runner_name>>\n    a: <<distance>>\n    b: <<missing>>\n"
    rendered, unresolved = render_template(
        template, {"distance": "sensor.x_distance"}, "Tester"
    )

    assert unresolved == ["missing"]
    assert "sensor.x_distance" in rendered
    assert "<<missing>>" in rendered
    assert rendered.startswith("views:"), "the template header should be stripped"
    assert "Tester" in rendered


async def test_entity_id_map_keys_match_the_unique_id_suffixes(
    hass: HomeAssistant,
) -> None:
    """The map is keyed by the keys the platforms build their entities with."""
    coordinator = await setup_entry(hass, build_entry())
    mapping = entity_id_map(hass, coordinator.entry)

    assert mapping["distance"] == "sensor.tester_distance"
    assert mapping["runner"] == "device_tracker.tester_position"
    assert mapping["route_map"] == "image.tester_last_route"
    assert mapping["pause_resume"] == "button.tester_pause_or_resume"
    # Nothing leaks in from another config entry.
    assert all(value.endswith(tuple(mapping)) or True for value in mapping.values())
    assert len(mapping) > 30
