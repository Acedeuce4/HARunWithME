"""Follower notifications: waypoint scheduling, message text and delivery."""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
from typing import Any

from homeassistant.components.notify import (
    ATTR_MESSAGE,
    ATTR_TITLE,
    DOMAIN as NOTIFY_DOMAIN,
    SERVICE_SEND_MESSAGE,
)
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import RunMode
from .metrics import format_duration
from .models import RunData, RunSummary
from .units import format_distance, format_pace

_LOGGER = logging.getLogger(__name__)

WAYPOINT_INTERVAL = "interval"
WAYPOINT_HALFWAY = "halfway"
WAYPOINT_FINAL = "final"


@dataclass(slots=True)
class Waypoint:
    """A distance milestone that triggers a follower update."""

    distance_m: float
    kind: str


def auto_interval(target_distance_m: float | None) -> float:
    """Pick a waypoint interval that keeps the number of updates sensible."""
    if target_distance_m is None or target_distance_m <= 0:
        return 1000.0
    if target_distance_m <= 5000:
        return 1000.0
    if target_distance_m <= 15000:
        return 2000.0
    return 5000.0


class WaypointPlanner:
    """Decides which milestones have been reached, each exactly once."""

    def __init__(self) -> None:
        """Create an unconfigured planner."""
        self.interval_m: float = 1000.0
        self.target_m: float | None = None
        self._marks: dict[float, str] = {}
        self._fired: set[float] = set()
        self._next_open_mark: float = 0.0

    def configure(
        self, target_distance_m: float | None, interval_override: float | None = None
    ) -> None:
        """Build the milestone list for a run."""
        self.interval_m = (
            interval_override
            if interval_override and interval_override > 0
            else auto_interval(target_distance_m)
        )
        self.target_m = target_distance_m if target_distance_m and target_distance_m > 0 else None
        self._marks = {}
        self._fired = set()
        self._next_open_mark = self.interval_m

        if self.target_m is None:
            return

        # Interval marks strictly inside the run; the finish is announced
        # separately so it always carries the full summary.
        mark = self.interval_m
        while mark < self.target_m - 1.0:
            self._marks[round(mark, 1)] = WAYPOINT_INTERVAL
            mark += self.interval_m

        halfway = round(self.target_m / 2.0, 1)
        if 0 < halfway < self.target_m - 1.0:
            self._marks[halfway] = WAYPOINT_HALFWAY

        final = round(self.target_m - 1000.0, 1)
        if final > 1.0 and self.target_m > 2000.0:
            self._marks[final] = WAYPOINT_FINAL

    @property
    def next_mark_m(self) -> float | None:
        """Distance of the next milestone, for display."""
        if self.target_m is None:
            return self._next_open_mark
        pending = sorted(m for m in self._marks if m not in self._fired)
        return pending[0] if pending else self.target_m

    def reached(self, distance_m: float) -> list[Waypoint]:
        """Return milestones newly reached at ``distance_m``."""
        reached: list[Waypoint] = []
        if self.target_m is None:
            while self._next_open_mark <= distance_m:
                reached.append(Waypoint(self._next_open_mark, WAYPOINT_INTERVAL))
                self._next_open_mark += self.interval_m
            return reached

        for mark in sorted(self._marks):
            if mark in self._fired or mark > distance_m:
                continue
            self._fired.add(mark)
            reached.append(Waypoint(mark, self._marks[mark]))
        return reached

    def to_dict(self) -> dict[str, Any]:
        """Serialise for restart resilience."""
        return {
            "interval_m": self.interval_m,
            "target_m": self.target_m,
            "marks": {str(k): v for k, v in self._marks.items()},
            "fired": sorted(self._fired),
            "next_open_mark": self._next_open_mark,
        }

    def restore(self, data: dict[str, Any]) -> None:
        """Rebuild from :meth:`to_dict`."""
        self.interval_m = float(data.get("interval_m", 1000.0))
        self.target_m = data.get("target_m")
        self._marks = {float(k): v for k, v in (data.get("marks") or {}).items()}
        self._fired = {float(m) for m in data.get("fired", [])}
        self._next_open_mark = float(data.get("next_open_mark", self.interval_m))


# --------------------------------------------------------------- message text


def _eta_text(hass: HomeAssistant, data: RunData) -> str | None:
    """Render the ETA line, or None when the run has no finish line."""
    if data.eta is None:
        return None
    clock = dt_util.as_local(data.eta).strftime("%H:%M")
    if data.remaining_s is None:
        return f"ETA {clock}"
    return f"ETA {clock} ({format_duration(data.remaining_s)})"


def waypoint_message(hass: HomeAssistant, data: RunData, waypoint: Waypoint) -> str:
    """Compose a mid-run update."""
    lines: list[str] = []
    if waypoint.kind == WAYPOINT_HALFWAY:
        lines.append(f"Halfway — {format_distance(hass, data.distance_m, 1)} done")
    elif waypoint.kind == WAYPOINT_FINAL:
        lines.append(f"Final stretch — {format_distance(hass, data.distance_m, 1)} done")
    else:
        lines.append(f"{format_distance(hass, waypoint.distance_m, 1)} done")

    pace_line = (
        f"Pace {format_pace(hass, data.current_pace_s_per_km)}"
        f" · avg {format_pace(hass, data.avg_pace_s_per_km)}"
    )
    if data.heart_rate:
        pace_line += f" · HR {data.heart_rate}"
    lines.append(pace_line)

    tail: list[str] = []
    if data.remaining_m is not None:
        tail.append(f"{format_distance(hass, data.remaining_m, 1)} to go")
    eta = _eta_text(hass, data)
    if eta:
        tail.append(eta)
    if not tail:
        tail.append(f"Elapsed {format_duration(data.elapsed_s)}")
    lines.append(" · ".join(tail))

    return "\n".join(lines)


def start_message(hass: HomeAssistant, data: RunData) -> str:
    """Compose the run-started update."""
    if data.mode is RunMode.GPX and data.route_name:
        detail = f"{data.route_name} ({format_distance(hass, data.target_distance_m, 1)})"
    elif data.target_distance_m:
        detail = f"target {format_distance(hass, data.target_distance_m, 1)}"
    else:
        detail = "free run"
    return f"Run started — {detail}"


def finish_message(hass: HomeAssistant, summary: RunSummary) -> str:
    """Compose the post-run summary, including the split table."""
    lines = [
        f"Finished {format_distance(hass, summary.distance_m, 2)}"
        f" in {format_duration(summary.elapsed_s)}",
        f"Avg pace {format_pace(hass, summary.avg_pace_s_per_km)}"
        f" · moving {format_duration(summary.moving_s)}",
    ]
    if summary.avg_heart_rate:
        lines.append(
            f"HR avg {summary.avg_heart_rate} · max {summary.max_heart_rate or '--'}"
        )
    if summary.elevation_gain_m:
        lines.append(f"Climb {summary.elevation_gain_m:.0f} m")

    auto_splits = [s for s in summary.splits if not s.manual]
    if auto_splits:
        lines.append("")
        for split in auto_splits:
            marker = f"{format_distance(hass, split.distance_m, 0)}"
            line = f"{marker}: {format_pace(hass, split.pace_s_per_km)}"
            if split.avg_heart_rate:
                line += f" · {split.avg_heart_rate} bpm"
            lines.append(line)
    return "\n".join(lines)


def stall_message(hass: HomeAssistant, data: RunData, stalled_s: float) -> str:
    """Compose the no-movement alert."""
    return (
        f"No movement for {format_duration(stalled_s)}"
        f" at {format_distance(hass, data.distance_m, 1)}."
        " Tracking may have stopped, or the runner has."
    )


def battery_message(hass: HomeAssistant, data: RunData, level: int) -> str:
    """Compose the low-battery alert."""
    return (
        f"Runner's phone battery is at {level}% —"
        " live tracking may stop before the run ends."
    )


# ---------------------------------------------------------------- delivery


@dataclass(slots=True)
class NotifyTargets:
    """Where updates go."""

    follower_entities: list[str] = field(default_factory=list)
    legacy_services: list[str] = field(default_factory=list)
    runner_entity: str | None = None
    notify_runner: bool = True

    @property
    def has_targets(self) -> bool:
        """Whether anything is configured to receive updates."""
        return bool(self.follower_entities or self.legacy_services or self.runner_entity)


class Notifier:
    """Fans a message out to notify entities and legacy notify services."""

    def __init__(self, hass: HomeAssistant, runner_name: str) -> None:
        """Initialise for one runner."""
        self.hass = hass
        self.runner_name = runner_name
        self.targets = NotifyTargets()
        self.enabled = True

    def update_targets(self, targets: NotifyTargets) -> None:
        """Replace the configured targets."""
        self.targets = targets

    async def async_send(
        self,
        message: str,
        *,
        title: str | None = None,
        data: dict[str, Any] | None = None,
        followers: bool = True,
        runner: bool = True,
    ) -> None:
        """Deliver a message.

        ``data`` (mobile_app specifics such as channel or actions) can only be
        passed through legacy ``notify.mobile_app_*`` services; the entity-based
        ``notify.send_message`` action accepts a message and title only.
        """
        if not self.enabled:
            return

        full_title = title or f"🏃 {self.runner_name}"
        entity_targets: list[str] = []
        if followers:
            entity_targets.extend(self.targets.follower_entities)
        if runner and self.targets.notify_runner and self.targets.runner_entity:
            entity_targets.append(self.targets.runner_entity)
        entity_targets = list(dict.fromkeys(entity_targets))

        if entity_targets:
            try:
                await self.hass.services.async_call(
                    NOTIFY_DOMAIN,
                    SERVICE_SEND_MESSAGE,
                    {
                        ATTR_ENTITY_ID: entity_targets,
                        ATTR_MESSAGE: message,
                        ATTR_TITLE: full_title,
                    },
                    blocking=False,
                )
            except Exception as err:
                _LOGGER.error("Notify entities %s failed: %s", entity_targets, err)

        if followers:
            for service in self.targets.legacy_services:
                payload: dict[str, Any] = {
                    ATTR_MESSAGE: message,
                    ATTR_TITLE: full_title,
                }
                if data:
                    payload["data"] = data
                try:
                    await self.hass.services.async_call(
                        NOTIFY_DOMAIN, service, payload, blocking=False
                    )
                except Exception as err:
                    _LOGGER.error("Notify service notify.%s failed: %s", service, err)
