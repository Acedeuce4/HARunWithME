"""Shared test helpers: synthetic tracks with known ground truth."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import math

from custom_components.run_with_me.models import TrackPoint

# Brussels, as an arbitrary but realistic starting point.
START_LAT = 50.8503
START_LON = 4.3517

METRES_PER_DEGREE_LAT = 111_320.0


def metres_to_dlat(metres: float) -> float:
    """Convert a north-south offset in metres to degrees of latitude."""
    return metres / METRES_PER_DEGREE_LAT


def metres_to_dlon(metres: float, latitude: float) -> float:
    """Convert an east-west offset in metres to degrees of longitude."""
    return metres / (METRES_PER_DEGREE_LAT * math.cos(math.radians(latitude)))


def straight_track(
    total_m: float,
    step_m: float = 10.0,
    pace_s_per_km: float = 300.0,
    *,
    start: datetime | None = None,
    accuracy: float = 5.0,
    heart_rate: int | None = None,
    altitude_profile: float = 0.0,
) -> list[TrackPoint]:
    """Build a due-north track of ``total_m`` at a constant pace.

    ``altitude_profile`` is the total climb spread evenly over the track.
    """
    start = start or datetime(2026, 1, 1, 8, 0, 0, tzinfo=UTC)
    steps = round(total_m / step_m)
    seconds_per_step = (step_m / 1000.0) * pace_s_per_km
    points: list[TrackPoint] = []
    for index in range(steps + 1):
        points.append(
            TrackPoint(
                timestamp=start + timedelta(seconds=index * seconds_per_step),
                latitude=START_LAT + metres_to_dlat(index * step_m),
                longitude=START_LON,
                altitude=(
                    altitude_profile * index / steps if altitude_profile else None
                ),
                accuracy=accuracy,
                heart_rate=heart_rate,
            )
        )
    return points


def out_and_back_coords(
    leg_m: float = 5000.0, step_m: float = 25.0
) -> list[tuple[float, float, float | None]]:
    """Route geometry that goes north then returns along the same line."""
    steps = round(leg_m / step_m)
    out = [
        (START_LAT + metres_to_dlat(index * step_m), START_LON, None)
        for index in range(steps + 1)
    ]
    back = [
        (START_LAT + metres_to_dlat((steps - index) * step_m), START_LON, None)
        for index in range(1, steps + 1)
    ]
    return out + back


def write_gpx(
    path, coords: list[tuple[float, float, float | None]], name: str = "Test route"
) -> None:
    """Write a minimal GPX file for the given coordinates."""
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="tests" xmlns="http://www.topografix.com/GPX/1/1">',
        f"<trk><name>{name}</name><trkseg>",
    ]
    for lat, lon, elevation in coords:
        if elevation is None:
            lines.append(f'<trkpt lat="{lat:.8f}" lon="{lon:.8f}"/>')
        else:
            lines.append(
                f'<trkpt lat="{lat:.8f}" lon="{lon:.8f}"><ele>{elevation}</ele></trkpt>'
            )
    lines.append("</trkseg></trk></gpx>")
    path.write_text("\n".join(lines), encoding="utf-8")
