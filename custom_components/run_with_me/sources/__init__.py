"""Pluggable run data sources.

A source turns whatever a device publishes into :class:`TrackPoint` samples and
start/stop requests. The coordinator owns the run; sources only report.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Protocol

from homeassistant.core import HomeAssistant

from ..models import TrackPoint


class SourceSink(Protocol):
    """What a source may call on the coordinator."""

    def handle_point(self, point: TrackPoint) -> None:
        """Offer a position sample."""

    def handle_vitals(
        self, heart_rate: int | None = None, cadence: int | None = None
    ) -> None:
        """Offer current heart rate and cadence."""

    def handle_battery(self, level: int) -> None:
        """Offer the tracked device's battery level."""

    async def async_source_start_request(
        self, source: str, context: dict[str, Any] | None = None
    ) -> None:
        """Ask for a run to be started."""

    async def async_source_stop_request(self, source: str) -> None:
        """Ask for the current run to be finished."""


class RunSource(ABC):
    """Base class for run data sources."""

    name: str = "source"

    def __init__(self, hass: HomeAssistant, sink: SourceSink) -> None:
        """Initialise the source."""
        self.hass = hass
        self.sink = sink
        self._unsubscribers: list[Any] = []

    @abstractmethod
    async def async_setup(self) -> None:
        """Begin listening. Must be idempotent."""

    async def async_shutdown(self) -> None:
        """Stop listening and release subscriptions."""
        while self._unsubscribers:
            unsubscribe = self._unsubscribers.pop()
            unsubscribe()

    # The next two are optional hooks with a deliberate no-op default: most
    # sources have nothing to do on start or finish, so they are not abstract.
    async def async_on_run_started(self) -> None:  # noqa: B027
        """Hook: a run has begun. Default does nothing."""

    async def async_on_run_finished(self) -> None:  # noqa: B027
        """Hook: a run has ended. Default does nothing."""

    @property
    def available(self) -> bool:
        """Whether this source is currently producing data."""
        return bool(self._unsubscribers)
