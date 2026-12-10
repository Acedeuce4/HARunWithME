"""Binary sensors for RunWithMe."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import RunWithMeConfigEntry
from .const import RunStatus
from .coordinator import RunCoordinator
from .entity import RunWithMeEntity
from .models import RunData


@dataclass(frozen=True, kw_only=True)
class RunBinarySensorDescription(BinarySensorEntityDescription):
    """Describes a RunWithMe binary sensor."""

    value_fn: Callable[[RunData], bool]


BINARY_SENSORS: tuple[RunBinarySensorDescription, ...] = (
    RunBinarySensorDescription(
        key="run_active",
        translation_key="run_active",
        icon="mdi:run",
        device_class=BinarySensorDeviceClass.RUNNING,
        value_fn=lambda data: data.status is RunStatus.ACTIVE,
    ),
    RunBinarySensorDescription(
        key="paused",
        translation_key="paused",
        icon="mdi:pause-circle",
        value_fn=lambda data: data.status is RunStatus.PAUSED,
    ),
    RunBinarySensorDescription(
        key="stalled",
        translation_key="stalled",
        icon="mdi:alert-circle-outline",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=lambda data: data.stalled,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RunWithMeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the binary sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        RunWithMeBinarySensor(coordinator, description)
        for description in BINARY_SENSORS
    )


class RunWithMeBinarySensor(RunWithMeEntity, BinarySensorEntity):
    """A boolean aspect of the run state."""

    entity_description: RunBinarySensorDescription

    def __init__(
        self, coordinator: RunCoordinator, description: RunBinarySensorDescription
    ) -> None:
        """Initialise the binary sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool:
        """Current state."""
        return self.entity_description.value_fn(self.run)
