"""Home Assistant Companion app source.

Reads position from a ``device_tracker`` or ``person`` entity, heart rate,
cadence and battery from user-chosen sensors, and can drive the Companion app's
high-accuracy location mode for the duration of a run.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.components.notify import (
    ATTR_DATA,
    ATTR_MESSAGE,
    DOMAIN as NOTIFY_DOMAIN,
)
from homeassistant.const import (
    ATTR_GPS_ACCURACY,
    ATTR_LATITUDE,
    ATTR_LONGITUDE,
    STATE_HOME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util.location import distance as geo_distance

from ..models import TrackPoint
from . import RunSource, SourceSink

_LOGGER = logging.getLogger(__name__)

ATTR_ALTITUDE = "altitude"
ATTR_SPEED = "speed"

IGNORED_STATES = {STATE_UNAVAILABLE, STATE_UNKNOWN, None, ""}

# Auto-start heuristics: sustained running speed, away from home, for this long.
AUTO_START_SPEED_MS = 1.8
AUTO_START_WINDOW_S = 60.0
AUTO_START_MAX_WINDOW_S = 150.0

HIGH_ACCURACY_COMMAND = "command_high_accuracy_mode"
LOCATION_UPDATE_COMMAND = "request_location_update"


class CompanionSource(RunSource):
    """Position and vitals from the Companion app and chosen sensors."""

    name = "companion"

    def __init__(
        self,
        hass: HomeAssistant,
        sink: SourceSink,
        *,
        tracked_entity: str,
        heart_rate_entity: str | None = None,
        cadence_entity: str | None = None,
        battery_entity: str | None = None,
        high_accuracy_service: str | None = None,
        zone_auto_start: bool = False,
    ) -> None:
        """Initialise with the entities to follow."""
        super().__init__(hass, sink)
        self.tracked_entity = tracked_entity
        self.heart_rate_entity = heart_rate_entity
        self.cadence_entity = cadence_entity
        self.battery_entity = battery_entity
        self.high_accuracy_service = high_accuracy_service
        self.zone_auto_start = zone_auto_start

        self._heart_rate: int | None = None
        self._cadence: int | None = None
        self._auto_start_window: deque[tuple[datetime, float, float]] = deque()
        self._high_accuracy_on = False

    async def async_setup(self) -> None:
        """Subscribe to the tracked entity and the optional vitals sensors."""
        if self.available:
            return

        self._unsubscribers.append(
            async_track_state_change_event(
                self.hass, [self.tracked_entity], self._handle_location_event
            )
        )

        vitals = [
            entity
            for entity in (
                self.heart_rate_entity,
                self.cadence_entity,
                self.battery_entity,
            )
            if entity
        ]
        if vitals:
            self._unsubscribers.append(
                async_track_state_change_event(
                    self.hass, vitals, self._handle_sensor_event
                )
            )
        self._prime_from_current_states()

    def _prime_from_current_states(self) -> None:
        """Seed position and vitals from what the entities already report.

        Without this the runner's position stays unknown from startup until the
        phone next moves, which can be a long time if it is sitting at home.
        """
        for entity, setter in (
            (self.heart_rate_entity, self._set_heart_rate),
            (self.cadence_entity, self._set_cadence),
        ):
            if not entity:
                continue
            state = self.hass.states.get(entity)
            if state is not None and state.state not in IGNORED_STATES:
                setter(state.state)

        # Position last, so the seeded point carries the vitals cached above.
        tracker = self.hass.states.get(self.tracked_entity)
        if tracker is not None and tracker.state not in IGNORED_STATES:
            point = self._point_from_state(tracker)
            if point is not None:
                self.sink.handle_point(point)

    # ------------------------------------------------------------- listeners

    def _point_from_state(self, state: State) -> TrackPoint | None:
        """Read a tracker state as a TrackPoint, or None if it has no position."""
        latitude = state.attributes.get(ATTR_LATITUDE)
        longitude = state.attributes.get(ATTR_LONGITUDE)
        if latitude is None or longitude is None:
            return None

        return TrackPoint(
            timestamp=state.last_updated,
            latitude=float(latitude),
            longitude=float(longitude),
            altitude=_as_float(state.attributes.get(ATTR_ALTITUDE)),
            accuracy=_as_float(state.attributes.get(ATTR_GPS_ACCURACY)),
            heart_rate=self._heart_rate,
            cadence=self._cadence,
            speed=_as_float(state.attributes.get(ATTR_SPEED)),
            source=self.name,
        )

    @callback
    def _handle_location_event(self, event: Event[EventStateChangedData]) -> None:
        """Turn a tracker state change into a TrackPoint."""
        state = event.data["new_state"]
        if state is None or state.state in IGNORED_STATES:
            return

        point = self._point_from_state(state)
        if point is None:
            return
        self.sink.handle_point(point)

        if self.zone_auto_start:
            self._evaluate_auto_start(point, state.state)

    @callback
    def _handle_sensor_event(self, event: Event[EventStateChangedData]) -> None:
        """Cache a vitals or battery reading."""
        state = event.data["new_state"]
        if state is None or state.state in IGNORED_STATES:
            return
        entity_id = event.data["entity_id"]
        if entity_id == self.heart_rate_entity:
            self._set_heart_rate(state.state)
        elif entity_id == self.cadence_entity:
            self._set_cadence(state.state)
        elif entity_id == self.battery_entity:
            level = _as_float(state.state)
            if level is not None:
                self.sink.handle_battery(int(level))

    def _set_heart_rate(self, raw: Any) -> None:
        value = _as_float(raw)
        if value and value > 0:
            self._heart_rate = int(value)
            self.sink.handle_vitals(heart_rate=self._heart_rate)

    def _set_cadence(self, raw: Any) -> None:
        value = _as_float(raw)
        if value and value > 0:
            self._cadence = int(value)
            self.sink.handle_vitals(cadence=self._cadence)

    @property
    def heart_rate(self) -> int | None:
        """Last cached heart rate."""
        return self._heart_rate

    @property
    def cadence(self) -> int | None:
        """Last cached cadence."""
        return self._cadence

    # ------------------------------------------------------------ auto start

    def _evaluate_auto_start(self, point: TrackPoint, zone_state: str) -> None:
        """Request a run when the runner is out and moving at running speed."""
        if zone_state == STATE_HOME:
            self._auto_start_window.clear()
            return

        window = self._auto_start_window
        window.append((point.timestamp, point.latitude, point.longitude))
        cutoff = point.timestamp - timedelta(seconds=AUTO_START_MAX_WINDOW_S)
        while window and window[0][0] < cutoff:
            window.popleft()

        if len(window) < 2:
            return
        span = (window[-1][0] - window[0][0]).total_seconds()
        if span < AUTO_START_WINDOW_S:
            return

        travelled = 0.0
        for index in range(1, len(window)):
            step = geo_distance(
                window[index - 1][1],
                window[index - 1][2],
                window[index][1],
                window[index][2],
            )
            travelled += step or 0.0
        if travelled / span < AUTO_START_SPEED_MS:
            return

        window.clear()
        self.hass.async_create_task(
            self.sink.async_source_start_request(
                self.name, {"reason": "zone_exit_and_speed"}
            )
        )

    # ------------------------------------------------- companion app control

    async def async_on_run_started(self) -> None:
        """Ask the phone for a fresh fix and raise its location accuracy."""
        await self._async_send_command(LOCATION_UPDATE_COMMAND)
        await self.async_set_high_accuracy(True)

    async def async_on_run_finished(self) -> None:
        """Drop the phone back to its normal location mode."""
        await self.async_set_high_accuracy(False)

    async def async_set_high_accuracy(self, enabled: bool) -> None:
        """Toggle the Companion app's high-accuracy location mode."""
        if not self.high_accuracy_service or self._high_accuracy_on == enabled:
            return
        await self._async_send_command(
            HIGH_ACCURACY_COMMAND,
            {"command": "turn_on" if enabled else "turn_off"},
        )
        self._high_accuracy_on = enabled

    async def _async_send_command(
        self, command: str, data: dict[str, Any] | None = None
    ) -> None:
        """Send a Companion app command through its legacy notify service."""
        if not self.high_accuracy_service:
            return
        payload: dict[str, Any] = {ATTR_MESSAGE: command}
        if data:
            payload[ATTR_DATA] = data
        try:
            await self.hass.services.async_call(
                NOTIFY_DOMAIN, self.high_accuracy_service, payload, blocking=False
            )
        except Exception as err:
            _LOGGER.warning(
                "Companion command %s via notify.%s failed: %s",
                command,
                self.high_accuracy_service,
                err,
            )


def _as_float(value: Any) -> float | None:
    """Parse a state or attribute into a float, or None."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
