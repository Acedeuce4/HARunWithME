"""Unit handling.

Distances are stored in metres and exposed through sensors with a distance
device class, so Home Assistant converts them for imperial users on its own.
Pace has no device class, so it is converted and labelled here.
"""

from __future__ import annotations

from homeassistant.const import UnitOfLength
from homeassistant.core import HomeAssistant
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

METRES_PER_MILE = 1609.344


def is_imperial(hass: HomeAssistant) -> bool:
    """Whether this instance displays imperial units."""
    return hass.config.units is US_CUSTOMARY_SYSTEM


def distance_unit(hass: HomeAssistant) -> str:
    """Kilometres or miles, matching the instance's unit system."""
    return UnitOfLength.MILES if is_imperial(hass) else UnitOfLength.KILOMETERS


def pace_unit(hass: HomeAssistant) -> str:
    """Label for pace sensors."""
    return "min/mi" if is_imperial(hass) else "min/km"


def display_distance(hass: HomeAssistant, metres: float | None) -> float | None:
    """Convert metres to the displayed distance unit."""
    if metres is None:
        return None
    divisor = METRES_PER_MILE if is_imperial(hass) else 1000.0
    return metres / divisor


def display_pace_seconds(hass: HomeAssistant, pace_s_per_km: float | None) -> float | None:
    """Convert seconds per kilometre to seconds per displayed distance unit."""
    if pace_s_per_km is None:
        return None
    if is_imperial(hass):
        return pace_s_per_km * (METRES_PER_MILE / 1000.0)
    return pace_s_per_km


def format_distance(hass: HomeAssistant, metres: float | None, decimals: int = 2) -> str:
    """Render a distance with its unit, e.g. ``5.02 km``."""
    value = display_distance(hass, metres)
    if value is None:
        return "--"
    unit = "mi" if is_imperial(hass) else "km"
    return f"{value:.{decimals}f} {unit}"


def format_pace(hass: HomeAssistant, pace_s_per_km: float | None) -> str:
    """Render a pace with its unit, e.g. ``5:12 /km``."""
    value = display_pace_seconds(hass, pace_s_per_km)
    suffix = "/mi" if is_imperial(hass) else "/km"
    if value is None or value <= 0:
        return f"--:-- {suffix}"
    total = round(value)
    return f"{total // 60}:{total % 60:02d} {suffix}"
