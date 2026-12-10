"""Buttons to control a run."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import RunWithMeConfigEntry
from .const import RunStatus
from .coordinator import RunCoordinator
from .entity import RunWithMeEntity
from .models import RunData


@dataclass(frozen=True, kw_only=True)
class RunButtonDescription(ButtonEntityDescription):
    """Describes a RunWithMe button."""

    press_fn: Callable[[RunCoordinator], Awaitable[None]]
    available_fn: Callable[[RunData], bool] = lambda data: True


BUTTONS: tuple[RunButtonDescription, ...] = (
    RunButtonDescription(
        key="start_run",
        translation_key="start_run",
        icon="mdi:play",
        press_fn=lambda coordinator: coordinator.async_start_run(trigger="button"),
        available_fn=lambda data: not data.is_running,
    ),
    RunButtonDescription(
        key="pause_resume",
        translation_key="pause_resume",
        icon="mdi:pause",
        press_fn=lambda coordinator: coordinator.async_toggle_pause(),
        available_fn=lambda data: data.is_running,
    ),
    RunButtonDescription(
        key="stop_run",
        translation_key="stop_run",
        icon="mdi:stop",
        press_fn=lambda coordinator: coordinator.async_stop_run(reason="button"),
        available_fn=lambda data: data.is_running,
    ),
    RunButtonDescription(
        key="lap",
        translation_key="lap",
        icon="mdi:flag",
        press_fn=lambda coordinator: coordinator.async_lap(),
        available_fn=lambda data: data.status is RunStatus.ACTIVE,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RunWithMeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the control buttons."""
    coordinator = entry.runtime_data
    async_add_entities(
        RunWithMeButton(coordinator, description) for description in BUTTONS
    )


class RunWithMeButton(RunWithMeEntity, ButtonEntity):
    """A run control action."""

    entity_description: RunButtonDescription

    def __init__(
        self, coordinator: RunCoordinator, description: RunButtonDescription
    ) -> None:
        """Initialise the button."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        """Only offer actions that make sense for the current state."""
        return super().available and self.entity_description.available_fn(self.run)

    async def async_press(self) -> None:
        """Run the action."""
        await self.entity_description.press_fn(self.coordinator)
