"""Numbers for the distance target and waypoint interval."""

from __future__ import annotations

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberMode,
    RestoreNumber,
)
from homeassistant.const import UnitOfLength
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import RunWithMeConfigEntry
from .coordinator import RunCoordinator
from .entity import RunWithMeEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RunWithMeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the numbers."""
    coordinator = entry.runtime_data
    async_add_entities(
        [TargetDistanceNumber(coordinator), WaypointIntervalNumber(coordinator)]
    )


class TargetDistanceNumber(RunWithMeEntity, RestoreNumber):
    """Target distance for a distance-mode run."""

    _attr_translation_key = "target_distance"
    _attr_icon = "mdi:flag-checkered"
    _attr_device_class = NumberDeviceClass.DISTANCE
    _attr_native_unit_of_measurement = UnitOfLength.KILOMETERS
    _attr_native_min_value = 0.5
    _attr_native_max_value = 300.0
    _attr_native_step = 0.1
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: RunCoordinator) -> None:
        """Initialise the number."""
        super().__init__(coordinator, "target_distance")

    async def async_added_to_hass(self) -> None:
        """Restore the last target."""
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            self.coordinator.set_target_distance_km(last.native_value)

    @property
    def native_value(self) -> float:
        """Current target in kilometres."""
        return self.coordinator.target_distance_km

    async def async_set_native_value(self, value: float) -> None:
        """Set the target."""
        self.coordinator.set_target_distance_km(value)


class WaypointIntervalNumber(RunWithMeEntity, RestoreNumber):
    """Distance between follower updates; 0 scales it from the target."""

    _attr_translation_key = "waypoint_interval"
    _attr_icon = "mdi:map-marker-multiple"
    _attr_device_class = NumberDeviceClass.DISTANCE
    _attr_native_unit_of_measurement = UnitOfLength.METERS
    _attr_native_min_value = 0
    _attr_native_max_value = 20000
    _attr_native_step = 100
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: RunCoordinator) -> None:
        """Initialise the number."""
        super().__init__(coordinator, "waypoint_interval")

    async def async_added_to_hass(self) -> None:
        """Restore the last interval."""
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            self.coordinator.set_waypoint_interval_m(last.native_value)

    @property
    def native_value(self) -> float:
        """Configured interval in metres."""
        return self.coordinator.waypoint_interval_m

    async def async_set_native_value(self, value: float) -> None:
        """Set the interval."""
        self.coordinator.set_waypoint_interval_m(value)
