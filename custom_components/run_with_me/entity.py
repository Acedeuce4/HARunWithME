"""Shared entity base for RunWithMe."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import RunCoordinator
from .models import RunData


class RunWithMeEntity(CoordinatorEntity[RunCoordinator]):
    """Base entity: one device per tracked runner."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: RunCoordinator, key: str) -> None:
        """Initialise with a stable unique id derived from ``key``."""
        super().__init__(coordinator)
        self._key = key
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.entry.entry_id)},
            name=coordinator.runner_name,
            manufacturer="RunWithMe",
            model="Run tracker",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def run(self) -> RunData:
        """The current run snapshot."""
        return self.coordinator.data
