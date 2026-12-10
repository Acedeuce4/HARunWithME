"""Garmin LiveTrack source.

Consumes the optional ``ha-garmin-livetrack-monitor`` integration, which finds
Garmin LiveTrack session emails over IMAP and polls the session. That gives
three things the phone cannot: the watch's start button as a run trigger, real
heart rate, and watch-grade distance.

It reads both the integration's events and (optionally) its sensor attributes,
because the event payload shape is not a stable published contract. Field names
are matched loosely for the same reason.
"""

from __future__ import annotations

from datetime import datetime
import logging
import re
from typing import Any

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from ..const import (
    GARMIN_EVENT_ENDED,
    GARMIN_EVENT_POINT,
    GARMIN_EVENT_STARTED,
)
from ..models import TrackPoint
from . import RunSource, SourceSink

_LOGGER = logging.getLogger(__name__)

STATE_ACTIVE = "active"
STATE_FINISHED = "finished"

# Where the monitor says who an event is about. The first two are what it
# actually sends; the rest are kept for other or older versions.
IDENTITY_KEYS = ("person_id", "person_name", "prefix", "person", "name", "entry_id")


def _normalise_identity(value: str) -> str:
    """Reduce a name or prefix to a comparable slug."""
    return re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")


def _first(data: dict[str, Any], *keys: str) -> Any:
    """Return the first present, non-None value among ``keys``."""
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return None


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_int(value: Any) -> int | None:
    number = _as_float(value)
    return int(number) if number is not None else None


def parse_livetrack_payload(data: dict[str, Any]) -> TrackPoint | None:
    """Build a TrackPoint from a LiveTrack event payload or sensor attributes."""
    latitude = _as_float(_first(data, "latitude", "lat"))
    longitude = _as_float(_first(data, "longitude", "lon", "lng"))
    if latitude is None or longitude is None:
        return None

    speed = _as_float(_first(data, "speed", "speed_ms"))
    if speed is None:
        speed_kmh = _as_float(data.get("speed_kmh"))
        if speed_kmh is not None:
            speed = speed_kmh / 3.6

    distance = _as_float(_first(data, "distance_m"))
    if distance is None:
        distance_km = _as_float(_first(data, "distance_km", "distance"))
        if distance_km is not None:
            distance = distance_km * 1000.0

    timestamp: datetime | None = None
    raw_time = _first(data, "timestamp", "time", "point_time")
    if isinstance(raw_time, datetime):
        timestamp = raw_time
    elif isinstance(raw_time, str):
        timestamp = dt_util.parse_datetime(raw_time)

    return TrackPoint(
        timestamp=timestamp or dt_util.utcnow(),
        latitude=latitude,
        longitude=longitude,
        altitude=_as_float(_first(data, "altitude", "alt", "elevation")),
        accuracy=None,  # the watch reports no accuracy figure; trust it
        heart_rate=_as_int(_first(data, "heartrate", "heart_rate", "hr")),
        cadence=_as_int(_first(data, "cadence", "cad")),
        speed=speed,
        source_distance=distance,
        source="garmin",
    )


class GarminLiveTrackSource(RunSource):
    """Watch-driven start/stop, heart rate, cadence and distance."""

    name = "garmin"

    def __init__(
        self,
        hass: HomeAssistant,
        sink: SourceSink,
        *,
        sensor_entity: str | None = None,
        prefix: str | None = None,
        auto_start: bool = True,
        auto_stop: bool = True,
    ) -> None:
        """Initialise the source."""
        super().__init__(hass, sink)
        self.sensor_entity = sensor_entity
        self.prefix = prefix
        self.auto_start = auto_start
        self.auto_stop = auto_stop
        self._last_signature: tuple[Any, ...] | None = None
        self._heart_rate: int | None = None
        self._cadence: int | None = None
        self._seen_data = False

    async def async_setup(self) -> None:
        """Subscribe to LiveTrack events and, if given, its sensor entity."""
        if self.available:
            return

        self._unsubscribers.append(
            self.hass.bus.async_listen(GARMIN_EVENT_STARTED, self._handle_started)
        )
        self._unsubscribers.append(
            self.hass.bus.async_listen(GARMIN_EVENT_POINT, self._handle_point_event)
        )
        self._unsubscribers.append(
            self.hass.bus.async_listen(GARMIN_EVENT_ENDED, self._handle_ended)
        )
        if self.sensor_entity:
            self._unsubscribers.append(
                async_track_state_change_event(
                    self.hass, [self.sensor_entity], self._handle_sensor_event
                )
            )

    @property
    def available(self) -> bool:
        """Whether the source is subscribed."""
        return bool(self._unsubscribers)

    @property
    def receiving(self) -> bool:
        """Whether any LiveTrack data has actually arrived."""
        return self._seen_data

    @property
    def heart_rate(self) -> int | None:
        """Last heart rate reported by the watch."""
        return self._heart_rate

    @property
    def cadence(self) -> int | None:
        """Last cadence reported by the watch."""
        return self._cadence

    # -------------------------------------------------------------- handlers

    def _matches_prefix(self, data: dict[str, Any]) -> bool:
        """Filter events when several LiveTrack people are configured.

        The monitor identifies the subject by ``person_id`` and ``person_name``;
        the configured prefix is the entity prefix, which is usually the first
        name while the event carries the full one. So both sides are normalised
        and a leading-word match counts: prefix ``michiel`` matches person name
        ``Michiel Wouters``.
        """
        if not self.prefix:
            return True

        wanted = _normalise_identity(self.prefix)
        candidates = [
            _normalise_identity(str(data[key]))
            for key in IDENTITY_KEYS
            if isinstance(data.get(key), str) and str(data[key]).strip()
        ]
        if not candidates:
            # Nothing in the payload says who it is about, so there is nothing
            # to filter on. Dropping it would break the single-person setup.
            return True
        return any(
            candidate == wanted or candidate.startswith(f"{wanted}_")
            for candidate in candidates
        )

    @callback
    def _handle_started(self, event: Event) -> None:
        """The watch's start button, arriving as a LiveTrack event."""
        data = dict(event.data or {})
        if not self._matches_prefix(data):
            return
        self._seen_data = True
        self._last_signature = None
        if not self.auto_start:
            return
        self.hass.async_create_task(
            self.sink.async_source_start_request(
                self.name,
                {
                    "reason": "garmin_activity_started",
                    "activity_type": data.get("activity_type"),
                    "livetrack_url": data.get("livetrack_url"),
                },
            )
        )

    @callback
    def _handle_ended(self, event: Event) -> None:
        """The watch stopped the activity."""
        data = dict(event.data or {})
        if not self._matches_prefix(data):
            return
        if not self.auto_stop:
            return
        self.hass.async_create_task(self.sink.async_source_stop_request(self.name))

    @callback
    def _handle_point_event(self, event: Event) -> None:
        """A new LiveTrack trackpoint."""
        data = dict(event.data or {})
        if not self._matches_prefix(data):
            return
        self._ingest(data)

    @callback
    def _handle_sensor_event(self, event: Event[EventStateChangedData]) -> None:
        """Fall back to the LiveTrack sensor's attributes."""
        state = event.data["new_state"]
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return
        if state.state == STATE_ACTIVE:
            self._ingest(dict(state.attributes))
        elif state.state == STATE_FINISHED and self.auto_stop:
            self.hass.async_create_task(
                self.sink.async_source_stop_request(self.name)
            )

    def _ingest(self, data: dict[str, Any]) -> None:
        """Deduplicate and forward a payload."""
        point = parse_livetrack_payload(data)
        if point is None:
            return
        signature = (
            round(point.latitude, 6),
            round(point.longitude, 6),
            point.source_distance,
            point.heart_rate,
        )
        if signature == self._last_signature:
            return
        self._last_signature = signature
        self._seen_data = True

        if point.heart_rate is not None:
            self._heart_rate = point.heart_rate
        if point.cadence is not None:
            self._cadence = point.cadence
        self.sink.handle_vitals(
            heart_rate=point.heart_rate, cadence=point.cadence
        )
        self.sink.handle_point(point)
