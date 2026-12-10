"""GPX import, export and route-progress tracking.

All functions here do blocking file or XML work and must be called from the
executor, never from the event loop.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import logging
import math
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from homeassistant.util.location import distance as geo_distance

from .const import DEFAULT_ELEVATION_HYSTERESIS
from .models import Route, TrackPoint

_LOGGER = logging.getLogger(__name__)

EARTH_RADIUS_M = 6371008.8

GPXTPX_NS = "http://www.garmin.com/xmlschemas/TrackPointExtension/v1"

# How far ahead of the last matched segment to search. Covers a missed stretch
# of route without letting an out-and-back section match the wrong leg.
DEFAULT_LOOK_AHEAD = 120

# Uploaded GPX files are untrusted input; cap the size before handing bytes to
# an XML parser. A 10 MB GPX is already a ~200k-point track.
MAX_GPX_BYTES = 10 * 1024 * 1024


class RouteError(Exception):
    """Raised when a GPX file cannot be used as a route."""


@dataclass(slots=True)
class RouteTrack:
    """A route's geometry plus the cumulative distance at each point."""

    route: Route
    points: list[tuple[float, float, float | None]] = field(default_factory=list)
    cumulative: list[float] = field(default_factory=list)

    @property
    def length_m(self) -> float:
        """Total route length in metres."""
        return self.cumulative[-1] if self.cumulative else 0.0


def slugify_name(name: str) -> str:
    """Make a filesystem- and entity-safe slug from a route name."""
    slug = re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")
    return slug or "route"


def elevation_gain(
    altitudes: list[float | None], hysteresis: float = DEFAULT_ELEVATION_HYSTERESIS
) -> float:
    """Total climb, ignoring noise smaller than ``hysteresis``."""
    gain = 0.0
    reference: float | None = None
    for altitude in altitudes:
        if altitude is None:
            continue
        if reference is None:
            reference = altitude
            continue
        change = altitude - reference
        if change > hysteresis:
            gain += change
            reference = altitude
        elif change < -hysteresis:
            reference = altitude
    return gain


def _build_track(
    name: str, slug: str, filename: str, points: list[tuple[float, float, float | None]]
) -> RouteTrack:
    """Compute cumulative distances, bounds and metadata for a point list."""
    cumulative = [0.0]
    for index in range(1, len(points)):
        previous = points[index - 1]
        current = points[index]
        step = geo_distance(previous[0], previous[1], current[0], current[1]) or 0.0
        cumulative.append(cumulative[-1] + step)

    lats = [p[0] for p in points]
    lons = [p[1] for p in points]
    route = Route(
        slug=slug,
        name=name,
        filename=filename,
        length_m=cumulative[-1] if cumulative else 0.0,
        elevation_gain_m=elevation_gain([p[2] for p in points]),
        point_count=len(points),
        bounds=(min(lats), min(lons), max(lats), max(lons)),
    )
    return RouteTrack(route=route, points=points, cumulative=cumulative)


def parse_gpx(path: Path, *, name: str | None = None) -> RouteTrack:
    """Read a GPX file into a :class:`RouteTrack`. Blocking."""
    import gpxpy

    try:
        size = path.stat().st_size
    except OSError as err:
        raise RouteError(f"Could not read {path.name}: {err}") from err
    if size > MAX_GPX_BYTES:
        raise RouteError(
            f"GPX file is {size / 1_048_576:.1f} MB, over the "
            f"{MAX_GPX_BYTES // 1_048_576} MB limit"
        )

    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            gpx = gpxpy.parse(handle)
    except Exception as err:  # gpxpy raises a variety of parse errors
        raise RouteError(f"Could not parse GPX: {err}") from err

    points: list[tuple[float, float, float | None]] = []
    for track in gpx.tracks:
        for segment in track.segments:
            for point in segment.points:
                points.append((point.latitude, point.longitude, point.elevation))
    if not points:
        # Fall back to routes, then to a bare waypoint list.
        for gpx_route in gpx.routes:
            for point in gpx_route.points:
                points.append((point.latitude, point.longitude, point.elevation))
    if not points:
        points = [(p.latitude, p.longitude, p.elevation) for p in gpx.waypoints]

    if len(points) < 2:
        raise RouteError("GPX file contains fewer than two points")

    resolved_name = (
        name
        or (gpx.tracks[0].name if gpx.tracks and gpx.tracks[0].name else None)
        or gpx.name
        or path.stem
    )
    slug = slugify_name(resolved_name)
    return _build_track(resolved_name, slug, path.name, points)


def write_run_gpx(
    path: Path,
    track: list[TrackPoint],
    *,
    name: str,
    started_at: datetime,
) -> None:
    """Write a completed run as a GPX track with heart-rate extensions.

    Blocking. The result opens in Strava, Garmin Connect and any GPX viewer.
    """
    import gpxpy
    import gpxpy.gpx

    gpx = gpxpy.gpx.GPX()
    gpx.creator = "RunWithMe (Home Assistant)"
    gpx.name = name
    gpx.time = started_at
    gpx.nsmap["gpxtpx"] = GPXTPX_NS

    gpx_track = gpxpy.gpx.GPXTrack(name=name)
    gpx_track.type = "running"
    gpx.tracks.append(gpx_track)
    segment = gpxpy.gpx.GPXTrackSegment()
    gpx_track.segments.append(segment)

    for point in track:
        gpx_point = gpxpy.gpx.GPXTrackPoint(
            latitude=point.latitude,
            longitude=point.longitude,
            elevation=point.altitude,
            time=point.timestamp,
            horizontal_dilution=None,
        )
        if point.heart_rate is not None or point.cadence is not None:
            extension = ET.Element(f"{{{GPXTPX_NS}}}TrackPointExtension")
            if point.heart_rate is not None:
                child = ET.SubElement(extension, f"{{{GPXTPX_NS}}}hr")
                child.text = str(point.heart_rate)
            if point.cadence is not None:
                child = ET.SubElement(extension, f"{{{GPXTPX_NS}}}cad")
                child.text = str(point.cadence)
            gpx_point.extensions.append(extension)
        segment.points.append(gpx_point)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(gpx.to_xml(), encoding="utf-8")


def import_route_file(
    source: Path, routes_dir: Path, *, name: str | None = None
) -> RouteTrack:
    """Validate an uploaded GPX and copy it into the routes directory.

    Blocking. Parsing happens before the copy so an invalid file never lands.
    """
    track = parse_gpx(source, name=name)
    routes_dir.mkdir(parents=True, exist_ok=True)

    slug = track.route.slug
    target = routes_dir / f"{slug}.gpx"
    suffix = 2
    while target.exists():
        slug = f"{track.route.slug}_{suffix}"
        target = routes_dir / f"{slug}.gpx"
        suffix += 1

    target.write_bytes(source.read_bytes())
    track.route.slug = slug
    track.route.filename = target.name
    return track


def load_route(routes_dir: Path, route: Route) -> RouteTrack:
    """Load a stored route by metadata. Blocking."""
    path = routes_dir / route.filename
    if not path.exists():
        raise RouteError(f"Route file missing: {path}")
    track = parse_gpx(path, name=route.name)
    # Keep the stored identity; the file may have been renamed on import.
    track.route.slug = route.slug
    track.route.filename = route.filename
    return track


def delete_route_file(routes_dir: Path, route: Route) -> None:
    """Remove a stored route file, ignoring an already-missing file."""
    (routes_dir / route.filename).unlink(missing_ok=True)


def _to_local_xy(
    lat: float, lon: float, ref_lat: float, ref_lon: float
) -> tuple[float, float]:
    """Equirectangular projection to metres, accurate enough over a segment."""
    x = math.radians(lon - ref_lon) * EARTH_RADIUS_M * math.cos(math.radians(ref_lat))
    y = math.radians(lat - ref_lat) * EARTH_RADIUS_M
    return x, y


def _project_on_segment(
    lat: float,
    lon: float,
    start: tuple[float, float, float | None],
    end: tuple[float, float, float | None],
) -> tuple[float, float]:
    """Project a point onto a segment.

    Returns ``(t, perpendicular_distance_m)`` where ``t`` is the clamped
    position along the segment in the range 0..1.
    """
    px, py = _to_local_xy(lat, lon, start[0], start[1])
    ex, ey = _to_local_xy(end[0], end[1], start[0], start[1])
    seg_len_sq = ex * ex + ey * ey
    if seg_len_sq <= 0:
        return 0.0, math.hypot(px, py)
    t = max(0.0, min(1.0, (px * ex + py * ey) / seg_len_sq))
    cx, cy = ex * t, ey * t
    return t, math.hypot(px - cx, py - cy)


class RouteProgress:
    """Tracks how far along a route the runner is.

    Searches forward from the last match with a bounded look-ahead, which is
    both cheap and immune to the lap-overlap problem a global nearest-point
    search has on out-and-back or multi-lap routes.
    """

    def __init__(self, track: RouteTrack, look_ahead: int = DEFAULT_LOOK_AHEAD) -> None:
        """Initialise at the start of the route."""
        self.track = track
        self.look_ahead = look_ahead
        self.index = 0
        self.distance_along_m = 0.0
        self.off_route_m: float | None = None

    @property
    def length_m(self) -> float:
        """Total route length."""
        return self.track.length_m

    @property
    def remaining_m(self) -> float:
        """Distance still to cover along the route."""
        return max(0.0, self.length_m - self.distance_along_m)

    @property
    def progress_pct(self) -> float:
        """Completion as a percentage of route length."""
        if self.length_m <= 0:
            return 0.0
        return min(100.0, 100.0 * self.distance_along_m / self.length_m)

    def update(self, lat: float, lon: float) -> float:
        """Advance progress for a new position and return metres along route."""
        points = self.track.points
        if len(points) < 2:
            return self.distance_along_m

        best_distance: float | None = None
        best_progress = self.distance_along_m
        best_index = self.index

        last_segment = len(points) - 2
        end = min(last_segment, self.index + self.look_ahead)
        for index in range(self.index, end + 1):
            t, perpendicular = _project_on_segment(
                lat, lon, points[index], points[index + 1]
            )
            if best_distance is None or perpendicular < best_distance:
                segment_length = (
                    self.track.cumulative[index + 1] - self.track.cumulative[index]
                )
                best_distance = perpendicular
                best_progress = self.track.cumulative[index] + t * segment_length
                best_index = index

        self.off_route_m = best_distance
        # Progress is monotonic: GPS noise must not rewind the runner.
        if best_progress >= self.distance_along_m:
            self.distance_along_m = best_progress
            self.index = best_index
        return self.distance_along_m
