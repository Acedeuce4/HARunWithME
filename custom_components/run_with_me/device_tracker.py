"""Device tracker mirroring the runner's position during a run.

This exists so the map card's trail comes from RunWithMe's filtered points
rather than the phone tracker's raw history.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.device_tracker import SourceType, TrackerEntity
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
    """Set up the runner tracker."""
    async_add_entities([RunWithMeTracker(entry.runtime_data)])


class RunWithMeTracker(RunWithMeEntity, TrackerEntity):
    """The runner's filtered position."""

    _attr_translation_key = "runner"
    _attr_icon = "mdi:run"

    def __init__(self, coordinator: RunCoordinator) -> None:
        """Initialise the tracker."""
        super().__init__(coordinator, "runner")

    @property
    def source_type(self) -> SourceType:
        """Positions come from GPS."""
        return SourceType.GPS

    @property
    def latitude(self) -> float | None:
        """Last known latitude."""
        return self.run.latitude

    @property
    def longitude(self) -> float | None:
        """Last known longitude."""
        return self.run.longitude

    @property
    def location_accuracy(self) -> int:
        """Accuracy of the last fix in metres."""
        accuracy = self.run.gps_accuracy
        return int(accuracy) if accuracy is not None else 0

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Run context, handy on a map card popup."""
        data = self.run
        return {
            "status": data.status.value,
            "distance_km": round(data.distance_m / 1000.0, 2),
            "altitude": data.altitude,
            "last_point_at": data.last_point_at,
        }
