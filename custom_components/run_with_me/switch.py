"""Switches for follower notifications and high-accuracy tracking."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import RunWithMeConfigEntry
from .coordinator import RunCoordinator
from .entity import RunWithMeEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RunWithMeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the switches."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            NotifyFollowersSwitch(coordinator),
            LiveActivitySwitch(coordinator),
            HighAccuracySwitch(coordinator),
        ]
    )


class NotifyFollowersSwitch(RunWithMeEntity, SwitchEntity, RestoreEntity):
    """Mute or unmute follower updates."""

    _attr_translation_key = "notify_followers"
    _attr_icon = "mdi:bell-ring"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: RunCoordinator) -> None:
        """Initialise the switch."""
        super().__init__(coordinator, "notify_followers")

    async def async_added_to_hass(self) -> None:
        """Restore the last choice."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None:
            self.coordinator.set_notify_enabled(last_state.state == "on")

    @property
    def is_on(self) -> bool:
        """Whether followers are being notified."""
        return self.coordinator.notify_enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable notifications."""
        self.coordinator.set_notify_enabled(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Mute notifications."""
        self.coordinator.set_notify_enabled(False)


class LiveActivitySwitch(RunWithMeEntity, SwitchEntity, RestoreEntity):
    """Show the run as a Live Activity (iOS) or Live Update (Android).

    Independent of the follower-notification switch: this controls the pinned
    Lock Screen card, that one controls the messages.
    """

    _attr_translation_key = "live_activity"
    _attr_icon = "mdi:cellphone-information"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: RunCoordinator) -> None:
        """Initialise the switch."""
        super().__init__(coordinator, "live_activity")

    async def async_added_to_hass(self) -> None:
        """Restore the last choice, falling back to the configured default."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state in ("on", "off"):
            self.coordinator.set_live_activity_enabled(last_state.state == "on")

    @property
    def is_on(self) -> bool:
        """Whether a live activity is being pushed."""
        return self.coordinator.live_activity_enabled

    @property
    def available(self) -> bool:
        """Needs at least one legacy mobile_app service to push to."""
        return super().available and bool(self.coordinator.live_activity.config.services)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Start showing the activity."""
        self.coordinator.set_live_activity_enabled(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Stop showing the activity and clear any current one."""
        self.coordinator.set_live_activity_enabled(False)


class HighAccuracySwitch(RunWithMeEntity, SwitchEntity):
    """Force the Companion app's high-accuracy location mode.

    The integration turns this on for the duration of a run by itself; the
    switch is for overriding that either way.
    """

    _attr_translation_key = "high_accuracy"
    _attr_icon = "mdi:crosshairs-gps"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: RunCoordinator) -> None:
        """Initialise the switch."""
        super().__init__(coordinator, "high_accuracy")

    @property
    def is_on(self) -> bool:
        """Whether high accuracy has been requested."""
        return self.coordinator.high_accuracy_requested

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Request high accuracy."""
        await self.coordinator.async_set_high_accuracy(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Release high accuracy."""
        await self.coordinator.async_set_high_accuracy(False)
