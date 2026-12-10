"""Selects for run mode and route."""

from __future__ import annotations

from typing import ClassVar

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import RunWithMeConfigEntry
from .const import RunMode
from .coordinator import RunCoordinator
from .entity import RunWithMeEntity

NO_ROUTE = "none"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RunWithMeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the selects."""
    coordinator = entry.runtime_data
    async_add_entities([RunModeSelect(coordinator), RouteSelect(coordinator)])


class RunModeSelect(RunWithMeEntity, SelectEntity, RestoreEntity):
    """How the next run is bounded."""

    _attr_translation_key = "run_mode"
    _attr_icon = "mdi:run-fast"
    _attr_options: ClassVar[list[str]] = [mode.value for mode in RunMode]

    def __init__(self, coordinator: RunCoordinator) -> None:
        """Initialise the select."""
        super().__init__(coordinator, "run_mode")

    async def async_added_to_hass(self) -> None:
        """Restore the previously selected mode."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if (
            last_state
            and last_state.state in self._attr_options
            and not self.run.is_running
        ):
            await self.coordinator.async_set_mode(last_state.state)

    @property
    def current_option(self) -> str:
        """Selected mode."""
        return self.run.mode.value

    async def async_select_option(self, option: str) -> None:
        """Change the mode."""
        await self.coordinator.async_set_mode(option)


class RouteSelect(RunWithMeEntity, SelectEntity, RestoreEntity):
    """Which imported GPX route the next GPX run follows."""

    _attr_translation_key = "route"
    _attr_icon = "mdi:map-marker-path"

    def __init__(self, coordinator: RunCoordinator) -> None:
        """Initialise the select."""
        super().__init__(coordinator, "route")

    async def async_added_to_hass(self) -> None:
        """Restore the previously selected route."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if (
            last_state
            and last_state.state in self.coordinator.routes
            and not self.run.is_running
        ):
            await self.coordinator.async_set_route(last_state.state)

    @property
    def options(self) -> list[str]:
        """Available route slugs."""
        routes = list(self.coordinator.routes)
        return routes or [NO_ROUTE]

    @property
    def current_option(self) -> str:
        """Selected route slug."""
        return self.run.route or NO_ROUTE

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Readable names and lengths for the available routes."""
        return {
            "routes": {
                route.slug: {
                    "name": route.name,
                    "length_km": round(route.length_m / 1000.0, 2),
                    "elevation_gain_m": round(route.elevation_gain_m),
                }
                for route in self.coordinator.routes.values()
            }
        }

    async def async_select_option(self, option: str) -> None:
        """Change the route."""
        if option == NO_ROUTE:
            return
        await self.coordinator.async_set_route(option)
