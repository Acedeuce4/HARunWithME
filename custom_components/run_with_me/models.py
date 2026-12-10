"""Data models for the RunWithMe integration.

Everything here is plain data: serialisable, no Home Assistant imports, no I/O.
That keeps the metric maths unit-testable without a running instance.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .const import RunMode, RunStatus


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


@dataclass(slots=True)
class TrackPoint:
    """A single accepted or candidate position sample."""

    timestamp: datetime
    latitude: float
    longitude: float
    altitude: float | None = None
    accuracy: float | None = None
    heart_rate: int | None = None
    cadence: int | None = None
    power: int | None = None
    """Watts, when the source reports it. Watch-only; a phone cannot."""
    speed: float | None = None
    """Speed in m/s as reported by the source, when available."""
    source_distance: float | None = None
    """Cumulative distance in metres as reported by the source (e.g. the watch)."""
    source: str = "companion"

    def to_dict(self) -> dict[str, Any]:
        """Serialise, dropping empty optional fields to keep stored runs small."""
        data: dict[str, Any] = {
            "t": _iso(self.timestamp),
            "lat": round(self.latitude, 6),
            "lon": round(self.longitude, 6),
        }
        if self.altitude is not None:
            data["alt"] = round(self.altitude, 1)
        if self.accuracy is not None:
            data["acc"] = round(self.accuracy, 1)
        if self.heart_rate is not None:
            data["hr"] = self.heart_rate
        if self.cadence is not None:
            data["cad"] = self.cadence
        if self.power is not None:
            data["pwr"] = self.power
        if self.speed is not None:
            data["spd"] = round(self.speed, 2)
        if self.source != "companion":
            data["src"] = self.source
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TrackPoint | None:
        """Deserialise; returns None when the record is unusable."""
        timestamp = _parse_dt(data.get("t"))
        lat = data.get("lat")
        lon = data.get("lon")
        if timestamp is None or lat is None or lon is None:
            return None
        return cls(
            timestamp=timestamp,
            latitude=float(lat),
            longitude=float(lon),
            altitude=data.get("alt"),
            accuracy=data.get("acc"),
            heart_rate=data.get("hr"),
            cadence=data.get("cad"),
            power=data.get("pwr"),
            speed=data.get("spd"),
            source=data.get("src", "companion"),
        )


@dataclass(slots=True)
class Split:
    """One completed split (automatic distance split, or a manual lap)."""

    index: int
    distance_m: float
    """Cumulative run distance at the end of this split."""
    split_distance_m: float
    """Length of this split alone."""
    elapsed_s: float
    """Cumulative elapsed time at the end of this split."""
    duration_s: float
    """Duration of this split alone."""
    pace_s_per_km: float | None
    avg_heart_rate: int | None = None
    elevation_gain_m: float = 0.0
    manual: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialise."""
        return {
            "index": self.index,
            "distance_m": round(self.distance_m, 1),
            "split_distance_m": round(self.split_distance_m, 1),
            "elapsed_s": round(self.elapsed_s, 1),
            "duration_s": round(self.duration_s, 1),
            "pace_s_per_km": (
                round(self.pace_s_per_km, 1) if self.pace_s_per_km is not None else None
            ),
            "avg_heart_rate": self.avg_heart_rate,
            "elevation_gain_m": round(self.elevation_gain_m, 1),
            "manual": self.manual,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Split:
        """Deserialise."""
        return cls(
            index=int(data.get("index", 0)),
            distance_m=float(data.get("distance_m", 0.0)),
            split_distance_m=float(data.get("split_distance_m", 0.0)),
            elapsed_s=float(data.get("elapsed_s", 0.0)),
            duration_s=float(data.get("duration_s", 0.0)),
            pace_s_per_km=data.get("pace_s_per_km"),
            avg_heart_rate=data.get("avg_heart_rate"),
            elevation_gain_m=float(data.get("elevation_gain_m", 0.0)),
            manual=bool(data.get("manual", False)),
        )


@dataclass(slots=True)
class Route:
    """Metadata for an imported GPX route."""

    slug: str
    name: str
    filename: str
    length_m: float
    elevation_gain_m: float
    point_count: int
    bounds: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    """(min_lat, min_lon, max_lat, max_lon)"""

    def to_dict(self) -> dict[str, Any]:
        """Serialise."""
        return {
            "slug": self.slug,
            "name": self.name,
            "filename": self.filename,
            "length_m": round(self.length_m, 1),
            "elevation_gain_m": round(self.elevation_gain_m, 1),
            "point_count": self.point_count,
            "bounds": list(self.bounds),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Route:
        """Deserialise."""
        bounds = data.get("bounds") or [0.0, 0.0, 0.0, 0.0]
        return cls(
            slug=data["slug"],
            name=data.get("name", data["slug"]),
            filename=data.get("filename", f"{data['slug']}.gpx"),
            length_m=float(data.get("length_m", 0.0)),
            elevation_gain_m=float(data.get("elevation_gain_m", 0.0)),
            point_count=int(data.get("point_count", 0)),
            bounds=(
                float(bounds[0]),
                float(bounds[1]),
                float(bounds[2]),
                float(bounds[3]),
            ),
        )


@dataclass(slots=True)
class RunSummary:
    """A finished run, as persisted in history."""

    run_id: str
    runner: str
    mode: str
    started_at: datetime
    finished_at: datetime
    distance_m: float
    elapsed_s: float
    moving_s: float
    route: str | None = None
    avg_pace_s_per_km: float | None = None
    avg_speed_ms: float | None = None
    avg_heart_rate: int | None = None
    max_heart_rate: int | None = None
    avg_cadence: int | None = None
    elevation_gain_m: float = 0.0
    calories: int | None = None
    time_to_5k_s: float | None = None
    time_to_10k_s: float | None = None
    splits: list[Split] = field(default_factory=list)
    gpx_path: str | None = None
    simplified_track: list[tuple[float, float]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialise."""
        return {
            "run_id": self.run_id,
            "runner": self.runner,
            "mode": self.mode,
            "route": self.route,
            "started_at": _iso(self.started_at),
            "finished_at": _iso(self.finished_at),
            "distance_m": round(self.distance_m, 1),
            "elapsed_s": round(self.elapsed_s, 1),
            "moving_s": round(self.moving_s, 1),
            "avg_pace_s_per_km": self.avg_pace_s_per_km,
            "avg_speed_ms": self.avg_speed_ms,
            "avg_heart_rate": self.avg_heart_rate,
            "max_heart_rate": self.max_heart_rate,
            "avg_cadence": self.avg_cadence,
            "elevation_gain_m": round(self.elevation_gain_m, 1),
            "calories": self.calories,
            "time_to_5k_s": self.time_to_5k_s,
            "time_to_10k_s": self.time_to_10k_s,
            "splits": [split.to_dict() for split in self.splits],
            "gpx_path": self.gpx_path,
            "simplified_track": [
                [round(lat, 5), round(lon, 5)] for lat, lon in self.simplified_track
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunSummary | None:
        """Deserialise; returns None when the record is unusable."""
        started_at = _parse_dt(data.get("started_at"))
        finished_at = _parse_dt(data.get("finished_at"))
        if started_at is None or finished_at is None:
            return None
        return cls(
            run_id=data.get("run_id", started_at.isoformat()),
            runner=data.get("runner", ""),
            mode=data.get("mode", RunMode.FREE.value),
            route=data.get("route"),
            started_at=started_at,
            finished_at=finished_at,
            distance_m=float(data.get("distance_m", 0.0)),
            elapsed_s=float(data.get("elapsed_s", 0.0)),
            moving_s=float(data.get("moving_s", 0.0)),
            avg_pace_s_per_km=data.get("avg_pace_s_per_km"),
            avg_speed_ms=data.get("avg_speed_ms"),
            avg_heart_rate=data.get("avg_heart_rate"),
            max_heart_rate=data.get("max_heart_rate"),
            avg_cadence=data.get("avg_cadence"),
            elevation_gain_m=float(data.get("elevation_gain_m", 0.0)),
            calories=data.get("calories"),
            time_to_5k_s=data.get("time_to_5k_s"),
            time_to_10k_s=data.get("time_to_10k_s"),
            splits=[Split.from_dict(s) for s in data.get("splits", [])],
            gpx_path=data.get("gpx_path"),
            simplified_track=[
                (float(p[0]), float(p[1]))
                for p in data.get("simplified_track", [])
                if isinstance(p, (list, tuple)) and len(p) >= 2
            ],
        )


@dataclass(slots=True)
class HistoryStats:
    """Aggregates derived from run history."""

    total_runs: int = 0
    runs_this_week: int = 0
    distance_this_week_m: float = 0.0
    distance_this_month_m: float = 0.0
    pr_5k_s: float | None = None
    pr_10k_s: float | None = None
    longest_run_m: float = 0.0
    last_run_at: datetime | None = None


@dataclass(slots=True)
class RunData:
    """Immutable snapshot pushed to entities on every update.

    Entities read only from this; they never reach into the engine.
    """

    status: RunStatus = RunStatus.IDLE
    mode: RunMode = RunMode.FREE
    route: str | None = None
    route_name: str | None = None
    run_id: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None

    distance_m: float = 0.0
    target_distance_m: float | None = None
    remaining_m: float | None = None
    progress_pct: float | None = None

    elapsed_s: float = 0.0
    moving_s: float = 0.0

    current_speed_ms: float | None = None
    avg_speed_ms: float | None = None
    current_pace_s_per_km: float | None = None
    avg_pace_s_per_km: float | None = None
    last_split_pace_s_per_km: float | None = None

    heart_rate: int | None = None
    avg_heart_rate: int | None = None
    max_heart_rate: int | None = None
    cadence: int | None = None
    power: int | None = None

    elevation_gain_m: float = 0.0
    calories: int | None = None

    eta: datetime | None = None
    remaining_s: float | None = None

    latitude: float | None = None
    longitude: float | None = None
    gps_accuracy: float | None = None
    altitude: float | None = None
    last_point_at: datetime | None = None

    stalled: bool = False
    point_count: int = 0
    rejected_points: int = 0
    active_sources: list[str] = field(default_factory=list)

    splits: list[Split] = field(default_factory=list)
    waypoint_interval_m: float | None = None
    next_waypoint_m: float | None = None

    history: HistoryStats = field(default_factory=HistoryStats)
    last_summary: RunSummary | None = None

    @property
    def is_running(self) -> bool:
        """Whether a run is in progress (active or paused)."""
        return self.status in (RunStatus.ACTIVE, RunStatus.PAUSED)
