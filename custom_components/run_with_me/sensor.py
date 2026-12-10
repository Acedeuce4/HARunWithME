"""Sensor entities for RunWithMe."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfLength,
    UnitOfPower,
    UnitOfSpeed,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType

from . import RunWithMeConfigEntry
from .const import RunStatus
from .coordinator import RunCoordinator
from .entity import RunWithMeEntity
from .metrics import format_duration
from .models import RunData
from .units import display_pace_seconds, format_pace, is_imperial, pace_unit

UNIT_BPM = "bpm"
UNIT_SPM = "spm"
UNIT_KCAL = "kcal"
UNIT_RUNS = "runs"


def _km(metres: float | None) -> float | None:
    return None if metres is None else metres / 1000.0


def _kmh(speed_ms: float | None) -> float | None:
    return None if speed_ms is None else speed_ms * 3.6


@dataclass(frozen=True, kw_only=True)
class RunSensorDescription(SensorEntityDescription):
    """Describes a RunWithMe sensor."""

    value_fn: Callable[[RunData], StateType | datetime]
    attrs_fn: Callable[[RunData], dict[str, Any]] | None = None
    is_pace: bool = False


def _pace_attrs(
    getter: Callable[[RunData], float | None],
) -> Callable[[RunData], dict[str, Any]]:
    """Attach a human-readable m:ss rendering to a pace sensor."""

    def _attrs(data: RunData) -> dict[str, Any]:
        return {"seconds_per_km": getter(data)}

    return _attrs


SENSORS: tuple[RunSensorDescription, ...] = (
    RunSensorDescription(
        key="status",
        translation_key="status",
        icon="mdi:run-fast",
        device_class=SensorDeviceClass.ENUM,
        options=[status.value for status in RunStatus],
        value_fn=lambda data: data.status.value,
        attrs_fn=lambda data: {
            "run_id": data.run_id,
            "mode": data.mode.value,
            "route": data.route_name,
            "started_at": data.started_at,
            "finished_at": data.finished_at,
            "active_sources": data.active_sources,
            "point_count": data.point_count,
            "rejected_points": data.rejected_points,
        },
    ),
    RunSensorDescription(
        key="distance",
        translation_key="distance",
        icon="mdi:map-marker-distance",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda data: _km(data.distance_m),
    ),
    RunSensorDescription(
        key="remaining_distance",
        translation_key="remaining_distance",
        icon="mdi:map-marker-path",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        suggested_display_precision=2,
        value_fn=lambda data: _km(data.remaining_m),
    ),
    RunSensorDescription(
        key="progress",
        translation_key="progress",
        icon="mdi:progress-check",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        value_fn=lambda data: data.progress_pct,
    ),
    RunSensorDescription(
        key="elapsed_time",
        translation_key="elapsed_time",
        icon="mdi:timer-outline",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_display_precision=0,
        value_fn=lambda data: round(data.elapsed_s),
        attrs_fn=lambda data: {"formatted": format_duration(data.elapsed_s)},
    ),
    RunSensorDescription(
        key="moving_time",
        translation_key="moving_time",
        icon="mdi:timer-play-outline",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_display_precision=0,
        value_fn=lambda data: round(data.moving_s),
        attrs_fn=lambda data: {"formatted": format_duration(data.moving_s)},
    ),
    RunSensorDescription(
        key="current_speed",
        translation_key="current_speed",
        icon="mdi:speedometer",
        device_class=SensorDeviceClass.SPEED,
        native_unit_of_measurement=UnitOfSpeed.KILOMETERS_PER_HOUR,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda data: _kmh(data.current_speed_ms),
    ),
    RunSensorDescription(
        key="average_speed",
        translation_key="average_speed",
        icon="mdi:speedometer-medium",
        device_class=SensorDeviceClass.SPEED,
        native_unit_of_measurement=UnitOfSpeed.KILOMETERS_PER_HOUR,
        suggested_display_precision=1,
        value_fn=lambda data: _kmh(data.avg_speed_ms),
    ),
    RunSensorDescription(
        key="current_pace",
        translation_key="current_pace",
        icon="mdi:timer-sand",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        is_pace=True,
        value_fn=lambda data: data.current_pace_s_per_km,
        attrs_fn=_pace_attrs(lambda data: data.current_pace_s_per_km),
    ),
    RunSensorDescription(
        key="average_pace",
        translation_key="average_pace",
        icon="mdi:timer-sand-complete",
        suggested_display_precision=0,
        is_pace=True,
        value_fn=lambda data: data.avg_pace_s_per_km,
        attrs_fn=_pace_attrs(lambda data: data.avg_pace_s_per_km),
    ),
    RunSensorDescription(
        key="last_split_pace",
        translation_key="last_split_pace",
        icon="mdi:timer-check-outline",
        suggested_display_precision=0,
        is_pace=True,
        value_fn=lambda data: data.last_split_pace_s_per_km,
        attrs_fn=_pace_attrs(lambda data: data.last_split_pace_s_per_km),
    ),
    RunSensorDescription(
        key="heart_rate",
        translation_key="heart_rate",
        icon="mdi:heart-pulse",
        native_unit_of_measurement=UNIT_BPM,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.heart_rate,
    ),
    RunSensorDescription(
        key="average_heart_rate",
        translation_key="average_heart_rate",
        icon="mdi:heart",
        native_unit_of_measurement=UNIT_BPM,
        value_fn=lambda data: data.avg_heart_rate,
    ),
    RunSensorDescription(
        key="max_heart_rate",
        translation_key="max_heart_rate",
        icon="mdi:heart-flash",
        native_unit_of_measurement=UNIT_BPM,
        value_fn=lambda data: data.max_heart_rate,
    ),
    RunSensorDescription(
        key="cadence",
        translation_key="cadence",
        icon="mdi:shoe-print",
        native_unit_of_measurement=UNIT_SPM,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.cadence,
    ),
    RunSensorDescription(
        key="power",
        translation_key="power",
        icon="mdi:flash",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda data: data.power,
    ),
    RunSensorDescription(
        key="elevation_gain",
        translation_key="elevation_gain",
        icon="mdi:slope-uphill",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.METERS,
        suggested_display_precision=0,
        value_fn=lambda data: data.elevation_gain_m,
    ),
    RunSensorDescription(
        key="calories",
        translation_key="calories",
        icon="mdi:fire",
        native_unit_of_measurement=UNIT_KCAL,
        suggested_display_precision=0,
        value_fn=lambda data: data.calories,
    ),
    RunSensorDescription(
        key="eta",
        translation_key="eta",
        icon="mdi:flag-checkered",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda data: data.eta,
    ),
    RunSensorDescription(
        key="remaining_time",
        translation_key="remaining_time",
        icon="mdi:timer-sand-paused",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_display_precision=0,
        value_fn=lambda data: (
            round(data.remaining_s) if data.remaining_s is not None else None
        ),
        attrs_fn=lambda data: {"formatted": format_duration(data.remaining_s)},
    ),
    RunSensorDescription(
        key="next_waypoint",
        translation_key="next_waypoint",
        icon="mdi:map-marker-right",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
        value_fn=lambda data: _km(data.next_waypoint_m),
    ),
    RunSensorDescription(
        key="splits",
        translation_key="splits",
        icon="mdi:format-list-numbered",
        value_fn=lambda data: len(data.splits),
        attrs_fn=lambda data: {
            "splits": [split.to_dict() for split in data.splits],
        },
    ),
    # --- history ----------------------------------------------------------
    RunSensorDescription(
        key="runs_this_week",
        translation_key="runs_this_week",
        icon="mdi:calendar-week",
        native_unit_of_measurement=UNIT_RUNS,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.history.runs_this_week,
        attrs_fn=lambda data: {
            "total_runs": data.history.total_runs,
            "last_run_at": data.history.last_run_at,
        },
    ),
    RunSensorDescription(
        key="distance_this_week",
        translation_key="distance_this_week",
        icon="mdi:calendar-week-begin",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        suggested_display_precision=1,
        value_fn=lambda data: _km(data.history.distance_this_week_m),
    ),
    RunSensorDescription(
        key="distance_this_month",
        translation_key="distance_this_month",
        icon="mdi:calendar-month",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        suggested_display_precision=1,
        value_fn=lambda data: _km(data.history.distance_this_month_m),
    ),
    RunSensorDescription(
        key="pr_5k",
        translation_key="pr_5k",
        icon="mdi:trophy",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_display_precision=0,
        value_fn=lambda data: (
            round(data.history.pr_5k_s) if data.history.pr_5k_s else None
        ),
        attrs_fn=lambda data: {"formatted": format_duration(data.history.pr_5k_s)},
    ),
    RunSensorDescription(
        key="pr_10k",
        translation_key="pr_10k",
        icon="mdi:trophy-award",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_display_precision=0,
        value_fn=lambda data: (
            round(data.history.pr_10k_s) if data.history.pr_10k_s else None
        ),
        attrs_fn=lambda data: {"formatted": format_duration(data.history.pr_10k_s)},
    ),
    RunSensorDescription(
        key="longest_run",
        translation_key="longest_run",
        icon="mdi:road-variant",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        suggested_display_precision=2,
        value_fn=lambda data: _km(data.history.longest_run_m),
    ),
    RunSensorDescription(
        key="last_run_summary",
        translation_key="last_run_summary",
        icon="mdi:clipboard-text-clock",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: (
            data.last_summary.run_id if data.last_summary else None
        ),
        # The track itself is deliberately left out: a few hundred coordinate
        # pairs in a state attribute bloats the recorder for no benefit. The
        # image entity and the saved GPX are where the route lives.
        attrs_fn=lambda data: (
            {
                key: value
                for key, value in data.last_summary.to_dict().items()
                if key != "simplified_track"
            }
            if data.last_summary
            else {}
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RunWithMeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        RunWithMeSensor(coordinator, description) for description in SENSORS
    )


class RunWithMeSensor(RunWithMeEntity, SensorEntity):
    """A single derived running metric."""

    entity_description: RunSensorDescription

    def __init__(
        self, coordinator: RunCoordinator, description: RunSensorDescription
    ) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description
        if description.is_pace:
            # Pace is reported in seconds so it graphs; the formatted m:ss
            # value lives in the attributes and is what dashboards show.
            self._attr_native_unit_of_measurement = (
                "s/mi" if is_imperial(coordinator.hass) else "s/km"
            )

    @property
    def native_value(self) -> StateType | datetime:
        """Current value."""
        value = self.entity_description.value_fn(self.run)
        if self.entity_description.is_pace and isinstance(value, (int, float)):
            converted = display_pace_seconds(self.hass, float(value))
            return round(converted) if converted is not None else None
        return value

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Extra attributes, including human-readable renderings."""
        description = self.entity_description
        attributes: dict[str, Any] = {}
        if description.attrs_fn is not None:
            attributes.update(description.attrs_fn(self.run))
        if description.is_pace:
            raw = description.value_fn(self.run)
            attributes["formatted"] = format_pace(
                self.hass, float(raw) if isinstance(raw, (int, float)) else None
            )
            attributes["unit"] = pace_unit(self.hass)
        return attributes or None
