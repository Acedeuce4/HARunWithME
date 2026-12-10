"""Live Activities (iOS) and Live Updates (Android) for a run in progress.

The Companion app turns a notification carrying ``live_update: true`` into a
Live Activity on the iOS Lock Screen and Dynamic Island, or a pinned Live Update
on Android 16+. One notification, identified by a stable ``tag``, is then
updated in place for the length of the run and cleared at the end.

Updates are deliberately coarse. Apple throttles frequent Live Activity pushes
and may drop them, and starting activities repeatedly spends a push-to-start
budget that fails silently once exhausted. So the 5-second run tick is sampled
rather than forwarded: at most one update per :data:`MIN_UPDATE_INTERVAL`
seconds, with the moments that matter — start, waypoint, pause, resume, stall,
finish — allowed through immediately.

Only legacy ``notify.mobile_app_*`` services can carry this payload. The
entity-based ``notify.send_message`` action takes a message and a title and
nothing else, so a follower who wants a Live Activity has to be configured as a
legacy service name.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
import logging
import time
from typing import Any

from homeassistant.components.notify import (
    ATTR_DATA,
    ATTR_MESSAGE,
    ATTR_TITLE,
    DOMAIN as NOTIFY_DOMAIN,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.util import dt as dt_util

from .const import RunMode, RunStatus
from .metrics import format_duration
from .models import RunData, RunSummary
from .units import format_distance, format_pace

_LOGGER = logging.getLogger(__name__)

# Apple drops pushes that arrive too fast; 30 s keeps a run readable without
# spending the budget. Run events bypass this.
MIN_UPDATE_INTERVAL = 30.0

# How long the finished run stays on the Lock Screen before being cleared away.
# Without a clear, an activity lingers until iOS expires it, up to 8 hours.
LINGER_AFTER_FINISH = 120.0

CLEAR_MESSAGE = "clear_notification"

ICON_RUNNING = "mdi:run-fast"
ICON_PAUSED = "mdi:pause-circle"
ICON_STALLED = "mdi:alert-circle"
ICON_FINISHED = "mdi:flag-checkered"

COLOR_RUNNING = "#4CAF50"
COLOR_PAUSED = "#FFA726"
COLOR_STALLED = "#EF5350"
COLOR_FINISHED = "#2196F3"

# A run in progress should win the Dynamic Island over a kitchen timer.
RELEVANCE_SCORE = 0.8


def activity_tag(entry_id: str) -> str:
    """Build the activity's id.

    The app allows letters, numbers, hyphens and underscores, up to 64
    characters, and a config entry id is 32 hex characters.
    """
    return f"runwithme_{entry_id}"


def activity_title(hass: HomeAssistant, data: RunData, runner_name: str) -> str:
    """Build the header, which is fixed for the life of the activity.

    Updates cannot change it, so it carries only what holds for the whole run:
    who is running and what they are aiming at.
    """
    if data.mode is RunMode.GPX and data.route_name:
        goal = data.route_name
    elif data.target_distance_m:
        goal = format_distance(hass, data.target_distance_m, 1)
    else:
        goal = "Free run"
    return f"{runner_name} · {goal}"


def activity_message(hass: HomeAssistant, data: RunData) -> str:
    """Build the body: the numbers worth reading at a glance."""
    if data.status is RunStatus.PAUSED:
        return f"Paused at {format_distance(hass, data.distance_m, 2)}"

    parts = [format_distance(hass, data.distance_m, 2)]
    pace = data.current_pace_s_per_km or data.avg_pace_s_per_km
    if pace:
        parts.append(format_pace(hass, pace))
    if data.heart_rate:
        parts.append(f"♥ {data.heart_rate}")
    return " · ".join(parts)


def activity_status_text(hass: HomeAssistant, data: RunData) -> str:
    """Build the short supplementary text.

    This is the one field always visible in the compact Dynamic Island, so it
    gets the single most useful number: when the run is expected to end, or how
    long it has been going when there is no finish line to predict.
    """
    if data.stalled:
        return "No movement"
    if data.status is RunStatus.PAUSED:
        return "Paused"
    if data.eta is not None:
        return f"ETA {dt_util.as_local(data.eta).strftime('%H:%M')}"
    return format_duration(data.elapsed_s)


def _appearance(data: RunData) -> tuple[str, str]:
    """Pick the icon and colour for the run's current state."""
    if data.status is RunStatus.FINISHED:
        return ICON_FINISHED, COLOR_FINISHED
    if data.stalled:
        return ICON_STALLED, COLOR_STALLED
    if data.status is RunStatus.PAUSED:
        return ICON_PAUSED, COLOR_PAUSED
    return ICON_RUNNING, COLOR_RUNNING


def build_payload(
    hass: HomeAssistant,
    data: RunData,
    *,
    tag: str,
    title: str,
    message: str,
    status_text: str,
    first: bool,
) -> dict[str, Any]:
    """Build a complete notify payload for the activity.

    Every field is resent on every update: the app does not necessarily carry
    omitted keys over from the previous push.
    """
    icon, colour = _appearance(data)
    fields: dict[str, Any] = {
        "tag": tag,
        "live_update": True,
        "critical_text": status_text,
        "notification_icon": icon,
        "notification_icon_color": colour,
        "color": colour,
        "relevance_score": RELEVANCE_SCORE,
    }

    # A progress bar needs both ends, so it only appears for a run that has a
    # finish line. Free runs get the text alone.
    target = data.target_distance_m
    if target and target > 0:
        fields["progress"] = max(0, min(round(data.distance_m), round(target)))
        fields["progress_max"] = round(target)

    if not first:
        # Quiet the repeats; neither key affects the initial alert.
        fields["silent"] = True
        fields["alert_once"] = True

    return {ATTR_TITLE: title, ATTR_MESSAGE: message, ATTR_DATA: fields}


@dataclass(slots=True)
class LiveActivityConfig:
    """What the coordinator hands over on every options change."""

    enabled: bool = False
    services: list[str] = field(default_factory=list)


class LiveActivityManager:
    """Owns one Live Activity per runner: start, throttled updates, teardown."""

    def __init__(self, hass: HomeAssistant, runner_name: str, entry_id: str) -> None:
        """Initialise for one runner, disabled until configured."""
        self.hass = hass
        self.runner_name = runner_name
        self.tag = activity_tag(entry_id)
        self.config = LiveActivityConfig()

        self._title: str | None = None
        self._live = False
        self._last_push = 0.0
        self._cancel_linger: Any = None

    # ------------------------------------------------------------- properties

    @property
    def enabled(self) -> bool:
        """Whether an activity can be pushed at all."""
        return self.config.enabled and bool(self.config.services)

    @property
    def active(self) -> bool:
        """Whether an activity is currently showing."""
        return self._live

    def configure(self, config: LiveActivityConfig) -> None:
        """Replace the configuration."""
        self.config = config

    # ------------------------------------------------------------- lifecycle

    async def async_start(self, data: RunData) -> None:
        """Start the activity for a new run."""
        self._cancel_pending_clear()
        if not self.enabled:
            _LOGGER.debug(
                "No live activity for this run: switch %s, %d target(s)",
                "on" if self.config.enabled else "off",
                len(self.config.services),
            )
            return
        # The title cannot be changed later, so it is fixed here and reused by
        # every update for the rest of the run.
        self._title = activity_title(self.hass, data, self.runner_name)
        self._live = True
        await self._async_push(data, first=True)

    async def async_update(self, data: RunData, *, force: bool = False) -> None:
        """Update the activity, subject to the push interval."""
        if not self._live:
            return
        if not self.enabled:
            # Turned off mid-run: take the activity down rather than freeze it
            # on the last numbers it happened to receive.
            await self.async_end()
            return
        if not force and time.monotonic() - self._last_push < MIN_UPDATE_INTERVAL:
            return
        await self._async_push(data, first=False)

    async def async_finish(self, data: RunData, summary: RunSummary) -> None:
        """Show the finished run, then clear it after a grace period."""
        if not self._live:
            return
        if not self.enabled:
            await self.async_end()
            return

        message = (
            f"Finished {format_distance(self.hass, summary.distance_m, 2)}"
            f" in {format_duration(summary.elapsed_s)}"
        )
        status = f"Avg {format_pace(self.hass, summary.avg_pace_s_per_km)}"
        await self._async_send(
            build_payload(
                self.hass,
                data,
                tag=self.tag,
                title=self._title or activity_title(self.hass, data, self.runner_name),
                message=message,
                status_text=status,
                first=False,
            )
        )

        self._cancel_pending_clear()
        # A wall-clock point rather than a loop delay, so the wait is driven by
        # the same clock as everything else here and can be tested.
        self._cancel_linger = async_track_point_in_utc_time(
            self.hass,
            self._handle_linger_elapsed,
            dt_util.utcnow() + timedelta(seconds=LINGER_AFTER_FINISH),
        )

    async def async_end(self) -> None:
        """Clear the activity now."""
        self._cancel_pending_clear()
        if not self._live:
            return
        self._live = False
        self._title = None
        for service in self.config.services:
            await self._async_call(
                service, {ATTR_MESSAGE: CLEAR_MESSAGE, ATTR_DATA: {"tag": self.tag}}
            )

    async def async_shutdown(self) -> None:
        """Take the activity down with the integration."""
        await self.async_end()

    # ---------------------------------------------------------------- plumbing

    @callback
    def _handle_linger_elapsed(self, _now: Any) -> None:
        """Clear the finished activity once it has been read."""
        self._cancel_linger = None
        self.hass.async_create_task(self.async_end())

    def _cancel_pending_clear(self) -> None:
        """Drop a scheduled clear, so a new run is not cut short by the old one."""
        if self._cancel_linger is not None:
            self._cancel_linger()
            self._cancel_linger = None

    async def _async_push(self, data: RunData, *, first: bool) -> None:
        """Send one update and record when it went out."""
        payload = build_payload(
            self.hass,
            data,
            tag=self.tag,
            title=self._title or activity_title(self.hass, data, self.runner_name),
            message=activity_message(self.hass, data),
            status_text=activity_status_text(self.hass, data),
            first=first,
        )
        await self._async_send(payload)
        # Real time, not the replay clock: a GPX replayed at 200x must not turn
        # into 200 times the pushes.
        self._last_push = time.monotonic()

    async def _async_send(self, payload: dict[str, Any]) -> None:
        """Fan one payload out to every configured phone."""
        for service in self.config.services:
            await self._async_call(service, dict(payload))

    async def _async_call(self, service: str, payload: dict[str, Any]) -> None:
        """Call one legacy notify service, surviving a failure."""
        if not self.hass.services.has_service(NOTIFY_DOMAIN, service):
            # Worth an error rather than a silent miss: a typo in the service
            # name looks exactly like the feature not working.
            _LOGGER.error(
                "Live activity target notify.%s does not exist."
                " Check the Companion app service name; the services starting"
                " notify.mobile_app_ are the valid ones",
                service,
            )
            return
        _LOGGER.debug(
            "Live activity -> notify.%s: %s", service, payload.get(ATTR_MESSAGE)
        )
        try:
            await self.hass.services.async_call(
                NOTIFY_DOMAIN, service, payload, blocking=False
            )
        except Exception as err:
            _LOGGER.error("Live activity via notify.%s failed: %s", service, err)
