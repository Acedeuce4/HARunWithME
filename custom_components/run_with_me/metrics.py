"""Running metric engine: filtering, distance, pace, splits.

This module holds all of the maths and none of the Home Assistant plumbing, so
it can be exercised against a recorded GPX in unit tests.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.util.location import distance as geo_distance

from .const import (
    DEFAULT_ELEVATION_HYSTERESIS,
    DEFAULT_MAX_GPS_ACCURACY,
    DEFAULT_MAX_SPEED,
    DEFAULT_MIN_MOVE_DISTANCE,
    DEFAULT_MOVING_SPEED_THRESHOLD,
    DEFAULT_PACE_WINDOW,
    DEFAULT_SPLIT_DISTANCE,
    DEFAULT_WEIGHT_KG,
    MAX_TRACK_POINTS,
    PR_DISTANCES,
)
from .models import Split, TrackPoint

_LOGGER = logging.getLogger(__name__)

# A gap longer than this (seconds) is treated as lost tracking rather than
# running: it still counts as elapsed time but never as moving time.
MAX_MOVING_GAP = 120.0

# Current speed/pace goes unavailable when the newest point is older than this.
STALE_POINT_SECONDS = 60.0

# kcal per kg per km while running. Crude but stable; documented as an estimate.
KCAL_PER_KG_PER_KM = 1.036

REJECT_ACCURACY = "accuracy"
REJECT_DUPLICATE = "duplicate"
REJECT_JITTER = "jitter"
REJECT_TELEPORT = "teleport"
REJECT_INVALID = "invalid"


@dataclass(slots=True)
class MetricsConfig:
    """Tunables for point acceptance and smoothing."""

    max_accuracy: float = DEFAULT_MAX_GPS_ACCURACY
    min_move: float = DEFAULT_MIN_MOVE_DISTANCE
    max_speed: float = DEFAULT_MAX_SPEED
    moving_threshold: float = DEFAULT_MOVING_SPEED_THRESHOLD
    pace_window: float = DEFAULT_PACE_WINDOW
    split_distance: float = DEFAULT_SPLIT_DISTANCE
    elevation_hysteresis: float = DEFAULT_ELEVATION_HYSTERESIS
    weight_kg: float = DEFAULT_WEIGHT_KG


@dataclass(slots=True)
class PointResult:
    """Outcome of feeding one sample to the engine."""

    accepted: bool
    reason: str | None = None
    delta_m: float = 0.0
    new_splits: list[Split] = field(default_factory=list)


def pace_from_speed(speed_ms: float | None) -> float | None:
    """Convert m/s to seconds per kilometre."""
    if not speed_ms or speed_ms <= 0:
        return None
    return 1000.0 / speed_ms


def format_pace(pace_s_per_km: float | None) -> str:
    """Render a pace as m:ss, the only format runners read fluently."""
    if pace_s_per_km is None or pace_s_per_km <= 0:
        return "--:--"
    total = round(pace_s_per_km)
    return f"{total // 60}:{total % 60:02d}"


def format_duration(seconds: float | None) -> str:
    """Render a duration as h:mm:ss, dropping the hour when zero."""
    if seconds is None:
        return "--:--"
    total = round(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


class MetricsEngine:
    """Accumulates one run's worth of samples into running metrics."""

    def __init__(
        self, config: MetricsConfig | None = None, *, trust_source_distance: bool = False
    ) -> None:
        """Initialise an idle engine."""
        self.config = config or MetricsConfig()
        self.trust_source_distance = trust_source_distance
        self.reset()

    # ------------------------------------------------------------------ state

    def reset(self) -> None:
        """Clear all run state."""
        self.started_at: datetime | None = None
        self.distance_m: float = 0.0
        self.moving_s: float = 0.0
        self.elevation_gain_m: float = 0.0
        self.splits: list[Split] = []
        self.track: list[TrackPoint] = []
        self.rejected_points: int = 0
        self.mark_times: dict[str, float] = {}

        self._paused_total_s: float = 0.0
        self._paused_at: datetime | None = None

        self._anchor: TrackPoint | None = None
        self._last_point: TrackPoint | None = None
        self._last_ts: datetime | None = None

        self._hr_sum: int = 0
        self._hr_count: int = 0
        self._hr_max: int | None = None
        self._last_hr: int | None = None
        self._cad_sum: int = 0
        self._cad_count: int = 0
        self._last_cad: int | None = None

        self._elev_ref: float | None = None

        self._pace_window: deque[tuple[float, datetime]] = deque()
        self._source_base: float | None = None
        self._distance_from_source = False

        self._next_split_m: float = self.config.split_distance
        self._split_index: int = 0
        self._split_start_distance: float = 0.0
        self._split_start_elapsed: float = 0.0
        self._split_hr_sum: int = 0
        self._split_hr_count: int = 0
        self._split_start_elevation: float = 0.0

        self._stall_anchor: TrackPoint | None = None
        self._stall_since: datetime | None = None

    def start(self, now: datetime) -> None:
        """Begin a run at ``now``."""
        self.reset()
        self.started_at = now
        self._stall_since = now

    # ----------------------------------------------------------------- timing

    def elapsed_s(self, now: datetime) -> float:
        """Wall-clock seconds since the start, excluding paused periods."""
        if self.started_at is None:
            return 0.0
        total = (now - self.started_at).total_seconds() - self._paused_total_s
        if self._paused_at is not None:
            total -= (now - self._paused_at).total_seconds()
        return max(0.0, total)

    def pause(self, now: datetime) -> None:
        """Mark the run paused."""
        if self._paused_at is None:
            self._paused_at = now

    def resume(self, now: datetime) -> None:
        """Mark the run resumed and bank the paused duration."""
        if self._paused_at is not None:
            self._paused_total_s += (now - self._paused_at).total_seconds()
            self._paused_at = None
        # Do not let the pause look like a teleport or a stall.
        self._last_ts = now
        self._stall_since = now
        if self._last_point is not None:
            self._stall_anchor = self._last_point

    @property
    def is_paused(self) -> bool:
        """Whether the engine is currently counting a pause."""
        return self._paused_at is not None

    # ------------------------------------------------------------------ input

    def add_point(self, point: TrackPoint) -> PointResult:
        """Filter and, if accepted, fold one sample into the metrics."""
        if self.started_at is None:
            return PointResult(False, REJECT_INVALID)

        cfg = self.config

        # Rule 0: a source-reported cumulative distance is authoritative when
        # the user trusts the watch, independent of GPS quality.
        if self.trust_source_distance and point.source_distance is not None:
            if self._source_base is None:
                self._source_base = point.source_distance
            candidate = point.source_distance - self._source_base
            if candidate >= self.distance_m:
                self._distance_from_source = True

        if point.latitude is None or point.longitude is None:
            return PointResult(False, REJECT_INVALID)

        # Rule 1: reject coarse fixes outright.
        if point.accuracy is not None and point.accuracy > cfg.max_accuracy:
            self.rejected_points += 1
            return PointResult(False, REJECT_ACCURACY)

        # Rule 4 (checked early): reject stale or duplicate timestamps.
        if self._last_ts is not None and point.timestamp <= self._last_ts:
            self.rejected_points += 1
            return PointResult(False, REJECT_DUPLICATE)

        dt = (point.timestamp - self._last_ts).total_seconds() if self._last_ts else None

        if self._anchor is None:
            # First fix: an anchor only, no distance yet.
            self._accept(point, 0.0, dt=None)
            return PointResult(True, None, 0.0)

        delta = geo_distance(
            self._anchor.latitude, self._anchor.longitude, point.latitude, point.longitude
        )
        if delta is None:
            self.rejected_points += 1
            return PointResult(False, REJECT_INVALID)

        # Rule 2: below the noise floor is standing still, not running.
        min_move = max(cfg.min_move, (point.accuracy or 0.0) / 2.0)
        if delta < min_move:
            self.rejected_points += 1
            # Time still passes while standing still, but the anchor is kept so
            # slow real movement eventually registers.
            self._last_ts = point.timestamp
            self._last_point = point
            return PointResult(False, REJECT_JITTER)

        # Rule 3: impossible speed means a tower jump. Keep the old anchor and
        # timestamp so the check relaxes naturally as the gap widens.
        if dt is not None and dt > 0 and (delta / dt) > cfg.max_speed:
            self.rejected_points += 1
            return PointResult(False, REJECT_TELEPORT)

        new_splits = self._accept(point, delta, dt=dt)
        return PointResult(True, None, delta, new_splits)

    def _accept(
        self, point: TrackPoint, delta: float, *, dt: float | None
    ) -> list[Split]:
        """Fold an accepted point into every derived metric."""
        previous_distance = self.distance_m

        if self._distance_from_source and point.source_distance is not None:
            assert self._source_base is not None
            candidate = point.source_distance - self._source_base
            self.distance_m = max(self.distance_m, candidate)
        else:
            self.distance_m += delta

        gained = self.distance_m - previous_distance

        # Moving time, from real progress rather than a reported speed value.
        if (
            dt is not None
            and 0 < dt <= MAX_MOVING_GAP
            and gained > 0
            and (gained / dt) > self.config.moving_threshold
        ):
            self.moving_s += dt

        self._absorb_elevation(point)

        self._pace_window.append((self.distance_m, point.timestamp))
        self._trim_pace_window()

        if len(self.track) < MAX_TRACK_POINTS:
            self.track.append(point)

        # Stall tracking: reset the clock whenever we have genuinely moved on.
        if self._stall_anchor is None:
            self._stall_anchor = point

        self._anchor = point
        self._last_point = point
        self._last_ts = point.timestamp

        return self._check_thresholds(previous_distance, gained, point, dt)

    def absorb_vitals(
        self, heart_rate: int | None, cadence: int | None = None
    ) -> None:
        """Sample heart rate and cadence into the run averages.

        Called on a fixed timer rather than per GPS point, so the averages are
        time-weighted the way a watch reports them and do not swing with the
        location update rate. Position samples carry heart rate too, but only
        so the exported GPX has it.
        """
        if heart_rate is not None and heart_rate > 0:
            self._last_hr = heart_rate
            self._hr_sum += heart_rate
            self._hr_count += 1
            self._split_hr_sum += heart_rate
            self._split_hr_count += 1
            if self._hr_max is None or heart_rate > self._hr_max:
                self._hr_max = heart_rate
        if cadence is not None and cadence > 0:
            self._last_cad = cadence
            self._cad_sum += cadence
            self._cad_count += 1

    def _absorb_elevation(self, point: TrackPoint) -> None:
        """Accumulate climb, ignoring barometric noise below the hysteresis."""
        if point.altitude is None:
            return
        if self._elev_ref is None:
            self._elev_ref = point.altitude
            return
        change = point.altitude - self._elev_ref
        if change > self.config.elevation_hysteresis:
            self.elevation_gain_m += change
            self._elev_ref = point.altitude
        elif change < -self.config.elevation_hysteresis:
            self._elev_ref = point.altitude

    def _trim_pace_window(self) -> None:
        """Drop samples older than the trailing distance window."""
        window = self.config.pace_window
        while len(self._pace_window) > 2:
            oldest_distance = self._pace_window[1][0]
            if self.distance_m - oldest_distance >= window:
                self._pace_window.popleft()
            else:
                break

    def _check_thresholds(
        self,
        previous_distance: float,
        gained: float,
        point: TrackPoint,
        dt: float | None,
    ) -> list[Split]:
        """Emit splits and record PR mark times crossed by this segment."""
        new_splits: list[Split] = []

        def crossing_time(target: float) -> datetime:
            """Interpolate when the run passed ``target`` metres."""
            if gained <= 0 or dt is None or dt <= 0:
                return point.timestamp
            fraction = max(0.0, min(1.0, (target - previous_distance) / gained))
            return point.timestamp - timedelta(seconds=dt * (1.0 - fraction))

        while self.distance_m >= self._next_split_m:
            target = self._next_split_m
            crossed_at = crossing_time(target)
            elapsed = self.elapsed_s(crossed_at)
            self._split_index += 1
            duration = elapsed - self._split_start_elapsed
            split_distance = target - self._split_start_distance
            new_splits.append(
                Split(
                    index=self._split_index,
                    distance_m=target,
                    split_distance_m=split_distance,
                    elapsed_s=elapsed,
                    duration_s=duration,
                    pace_s_per_km=(
                        duration / (split_distance / 1000.0) if split_distance > 0 and duration > 0 else None
                    ),
                    avg_heart_rate=(
                        round(self._split_hr_sum / self._split_hr_count)
                        if self._split_hr_count
                        else None
                    ),
                    elevation_gain_m=self.elevation_gain_m - self._split_start_elevation,
                )
            )
            self._split_start_distance = target
            self._split_start_elapsed = elapsed
            self._split_start_elevation = self.elevation_gain_m
            self._split_hr_sum = 0
            self._split_hr_count = 0
            self._next_split_m += self.config.split_distance

        for label, mark in PR_DISTANCES.items():
            if label not in self.mark_times and previous_distance < mark <= self.distance_m:
                self.mark_times[label] = self.elapsed_s(crossing_time(mark))

        self.splits.extend(new_splits)
        return new_splits

    def add_manual_lap(self, now: datetime) -> Split | None:
        """Close the current split early, as a lap button would."""
        if self.started_at is None:
            return None
        elapsed = self.elapsed_s(now)
        split_distance = self.distance_m - self._split_start_distance
        if split_distance <= 0:
            return None
        duration = elapsed - self._split_start_elapsed
        self._split_index += 1
        split = Split(
            index=self._split_index,
            distance_m=self.distance_m,
            split_distance_m=split_distance,
            elapsed_s=elapsed,
            duration_s=duration,
            pace_s_per_km=(
                duration / (split_distance / 1000.0) if duration > 0 else None
            ),
            avg_heart_rate=(
                round(self._split_hr_sum / self._split_hr_count)
                if self._split_hr_count
                else None
            ),
            elevation_gain_m=self.elevation_gain_m - self._split_start_elevation,
            manual=True,
        )
        self.splits.append(split)
        self._split_start_distance = self.distance_m
        self._split_start_elapsed = elapsed
        self._split_start_elevation = self.elevation_gain_m
        self._split_hr_sum = 0
        self._split_hr_count = 0
        # Keep automatic splits on their original absolute grid.
        self._next_split_m = (
            int(self.distance_m // self.config.split_distance) + 1
        ) * self.config.split_distance
        return split

    # ------------------------------------------------------------- derivation

    def current_speed_ms(self, now: datetime) -> float | None:
        """Smoothed speed over the trailing distance window."""
        if self._last_ts is None or self.is_paused:
            return None
        if (now - self._last_ts).total_seconds() > STALE_POINT_SECONDS:
            return None
        if len(self._pace_window) >= 2:
            first_distance, first_ts = self._pace_window[0]
            last_distance, last_ts = self._pace_window[-1]
            span = (last_ts - first_ts).total_seconds()
            if span > 0:
                return max(0.0, (last_distance - first_distance) / span)
        if self._last_point is not None and self._last_point.speed is not None:
            return max(0.0, self._last_point.speed)
        return None

    def current_pace_s_per_km(self, now: datetime) -> float | None:
        """Smoothed pace in seconds per kilometre."""
        return pace_from_speed(self.current_speed_ms(now))

    def average_speed_ms(self, now: datetime) -> float | None:
        """Average speed over moving time, falling back to elapsed time."""
        reference = self.moving_s or self.elapsed_s(now)
        if reference <= 0 or self.distance_m <= 0:
            return None
        return self.distance_m / reference

    def average_pace_s_per_km(self, now: datetime) -> float | None:
        """Average pace in seconds per kilometre."""
        return pace_from_speed(self.average_speed_ms(now))

    @property
    def last_split_pace_s_per_km(self) -> float | None:
        """Pace of the most recently completed split."""
        return self.splits[-1].pace_s_per_km if self.splits else None

    @property
    def heart_rate(self) -> int | None:
        """Most recent heart rate."""
        return self._last_hr

    @property
    def average_heart_rate(self) -> int | None:
        """Mean heart rate across the run."""
        return round(self._hr_sum / self._hr_count) if self._hr_count else None

    @property
    def max_heart_rate(self) -> int | None:
        """Peak heart rate."""
        return self._hr_max

    @property
    def cadence(self) -> int | None:
        """Most recent cadence."""
        return self._last_cad

    @property
    def average_cadence(self) -> int | None:
        """Mean cadence across the run."""
        return round(self._cad_sum / self._cad_count) if self._cad_count else None

    @property
    def last_point(self) -> TrackPoint | None:
        """Most recent usable position, accepted or jitter-filtered."""
        return self._last_point

    @property
    def calories(self) -> int | None:
        """Rough energy estimate; distance- and mass-based, not an HR model."""
        if self.distance_m <= 0:
            return None
        return round(
            self.config.weight_kg * (self.distance_m / 1000.0) * KCAL_PER_KG_PER_KM
        )

    def stalled_for(self, now: datetime, stall_distance: float) -> float:
        """Seconds since the runner last moved further than ``stall_distance``."""
        if self._last_point is None or self._stall_anchor is None:
            return 0.0
        moved = geo_distance(
            self._stall_anchor.latitude,
            self._stall_anchor.longitude,
            self._last_point.latitude,
            self._last_point.longitude,
        )
        if moved is not None and moved >= stall_distance:
            self._stall_anchor = self._last_point
            self._stall_since = self._last_point.timestamp
            return 0.0
        reference = self._stall_since or self.started_at
        if reference is None:
            return 0.0
        return max(0.0, (now - reference).total_seconds())

    def simplified_track(self, max_points: int) -> list[tuple[float, float]]:
        """Evenly thinned track, for thumbnails and summaries."""
        if not self.track:
            return []
        if len(self.track) <= max_points:
            return [(p.latitude, p.longitude) for p in self.track]
        step = len(self.track) / max_points
        indices = {int(i * step) for i in range(max_points)}
        indices.add(len(self.track) - 1)
        return [
            (self.track[i].latitude, self.track[i].longitude) for i in sorted(indices)
        ]

    # ------------------------------------------------------------ persistence

    def to_dict(self) -> dict[str, Any]:
        """Serialise enough state to resume this run after a restart."""
        return {
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "distance_m": self.distance_m,
            "moving_s": self.moving_s,
            "elevation_gain_m": self.elevation_gain_m,
            "splits": [s.to_dict() for s in self.splits],
            "track": [p.to_dict() for p in self.track],
            "rejected_points": self.rejected_points,
            "mark_times": self.mark_times,
            "paused_total_s": self._paused_total_s,
            "paused_at": self._paused_at.isoformat() if self._paused_at else None,
            "hr_sum": self._hr_sum,
            "hr_count": self._hr_count,
            "hr_max": self._hr_max,
            "last_hr": self._last_hr,
            "cad_sum": self._cad_sum,
            "cad_count": self._cad_count,
            "last_cad": self._last_cad,
            "elev_ref": self._elev_ref,
            "source_base": self._source_base,
            "distance_from_source": self._distance_from_source,
            "next_split_m": self._next_split_m,
            "split_index": self._split_index,
            "split_start_distance": self._split_start_distance,
            "split_start_elapsed": self._split_start_elapsed,
            "split_start_elevation": self._split_start_elevation,
            "split_hr_sum": self._split_hr_sum,
            "split_hr_count": self._split_hr_count,
        }

    def restore(self, data: dict[str, Any]) -> bool:
        """Rebuild state from :meth:`to_dict`. Returns False if unusable."""
        started_at = data.get("started_at")
        if not started_at:
            return False
        try:
            self.reset()
            self.started_at = datetime.fromisoformat(started_at)
            self.distance_m = float(data.get("distance_m", 0.0))
            self.moving_s = float(data.get("moving_s", 0.0))
            self.elevation_gain_m = float(data.get("elevation_gain_m", 0.0))
            self.splits = [Split.from_dict(s) for s in data.get("splits", [])]
            self.track = [
                p
                for p in (TrackPoint.from_dict(raw) for raw in data.get("track", []))
                if p is not None
            ]
            self.rejected_points = int(data.get("rejected_points", 0))
            self.mark_times = dict(data.get("mark_times") or {})
            self._paused_total_s = float(data.get("paused_total_s", 0.0))
            paused_at = data.get("paused_at")
            self._paused_at = datetime.fromisoformat(paused_at) if paused_at else None
            self._hr_sum = int(data.get("hr_sum", 0))
            self._hr_count = int(data.get("hr_count", 0))
            self._hr_max = data.get("hr_max")
            self._last_hr = data.get("last_hr")
            self._cad_sum = int(data.get("cad_sum", 0))
            self._cad_count = int(data.get("cad_count", 0))
            self._last_cad = data.get("last_cad")
            self._elev_ref = data.get("elev_ref")
            self._source_base = data.get("source_base")
            self._distance_from_source = bool(data.get("distance_from_source", False))
            self._next_split_m = float(
                data.get("next_split_m", self.config.split_distance)
            )
            self._split_index = int(data.get("split_index", 0))
            self._split_start_distance = float(data.get("split_start_distance", 0.0))
            self._split_start_elapsed = float(data.get("split_start_elapsed", 0.0))
            self._split_start_elevation = float(data.get("split_start_elevation", 0.0))
            self._split_hr_sum = int(data.get("split_hr_sum", 0))
            self._split_hr_count = int(data.get("split_hr_count", 0))
        except (TypeError, ValueError, KeyError) as err:
            _LOGGER.warning("Could not restore run state: %s", err)
            self.reset()
            return False

        if self.track:
            self._anchor = self.track[-1]
            self._last_point = self.track[-1]
            self._last_ts = self.track[-1].timestamp
            self._stall_anchor = self.track[-1]
            self._stall_since = self.track[-1].timestamp
            # Seed the pace window with the current cumulative distance so the
            # first post-restart point does not report a bogus speed spike.
            self._pace_window.append((self.distance_m, self.track[-1].timestamp))
        return True
