"""Run lifecycle coordinator: state machine, metrics fan-out, notifications."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from functools import partial
import logging
from pathlib import Path
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    CONF_AUTO_STOP_TIMEOUT,
    CONF_BATTERY_ENTITY,
    CONF_BATTERY_THRESHOLD,
    CONF_CADENCE_ENTITY,
    CONF_DEFAULT_MODE,
    CONF_DEFAULT_TARGET,
    CONF_ELEVATION_HYSTERESIS,
    CONF_FOLLOWER_ENTITIES,
    CONF_GARMIN_ENABLED,
    CONF_GARMIN_PREFIX,
    CONF_GARMIN_SENSOR,
    CONF_HEART_RATE_ENTITY,
    CONF_HIGH_ACCURACY_SERVICE,
    CONF_LEGACY_NOTIFY_SERVICES,
    CONF_LIVE_ACTIVITY,
    CONF_LIVETRACK_AUTO_START,
    CONF_LIVETRACK_ENABLED,
    CONF_MAX_GPS_ACCURACY,
    CONF_MAX_SPEED,
    CONF_MIN_MOVE_DISTANCE,
    CONF_MOVING_SPEED_THRESHOLD,
    CONF_NOTIFY_RUNNER,
    CONF_PACE_WINDOW,
    CONF_ROUTES,
    CONF_RUNNER_NAME,
    CONF_RUNNER_NOTIFY_ENTITY,
    CONF_SPLIT_DISTANCE,
    CONF_STALL_DISTANCE,
    CONF_STALL_TIMEOUT,
    CONF_TRACKED_ENTITY,
    CONF_TRUST_WATCH_DISTANCE,
    CONF_WATCH_AUTO_START,
    CONF_WAYPOINT_INTERVAL,
    CONF_WEIGHT_KG,
    CONF_ZONE_AUTO_START,
    DATA_DIR,
    DEFAULT_AUTO_STOP_TIMEOUT,
    DEFAULT_BATTERY_THRESHOLD,
    DEFAULT_ELEVATION_HYSTERESIS,
    DEFAULT_LIVE_ACTIVITY,
    DEFAULT_MAX_GPS_ACCURACY,
    DEFAULT_MAX_SPEED,
    DEFAULT_MIN_MOVE_DISTANCE,
    DEFAULT_MOVING_SPEED_THRESHOLD,
    DEFAULT_PACE_WINDOW,
    DEFAULT_SPLIT_DISTANCE,
    DEFAULT_STALL_DISTANCE,
    DEFAULT_STALL_TIMEOUT,
    DEFAULT_TARGET_DISTANCE,
    DEFAULT_WAYPOINT_INTERVAL,
    DEFAULT_WEIGHT_KG,
    DOMAIN,
    EVENT_RUN_FINISHED,
    EVENT_RUN_LAP,
    EVENT_RUN_PAUSED,
    EVENT_RUN_RESUMED,
    EVENT_RUN_STALLED,
    EVENT_RUN_STARTED,
    EVENT_RUN_WAYPOINT,
    ROUTES_SUBDIR,
    RUNS_SUBDIR,
    STATE_SAVE_DEBOUNCE,
    THUMBNAIL_POINTS,
    TICK_INTERVAL,
    RunMode,
    RunStatus,
)
from .live_activity import LiveActivityConfig, LiveActivityManager
from .livetrack import WATCHED_RUNNER
from .metrics import REJECT_JITTER, MetricsConfig, MetricsEngine, pace_from_speed
from .models import HistoryStats, Route, RunData, RunSummary, TrackPoint
from .notifier import (
    Notifier,
    NotifyTargets,
    Waypoint,
    WaypointPlanner,
    battery_message,
    finish_message,
    stall_message,
    start_message,
    waypoint_message,
)
from .routes import (
    RouteError,
    RouteProgress,
    RouteTrack,
    delete_route_file,
    import_route_file,
    load_route,
    parse_gpx,
    write_run_gpx,
)
from .sources import RunSource
from .sources.companion import CompanionSource
from .sources.garmin_livetrack import GarminLiveTrackSource
from .sources.livetrack import LiveTrackSource
from .storage import ActiveRunStore, RunHistoryStore

_LOGGER = logging.getLogger(__name__)

# Fallback pace used when replaying a GPX that carries no timestamps.
REPLAY_FALLBACK_PACE_S_PER_KM = 330.0
REPLAY_MAX_SLEEP = 2.0


class RunCoordinator(DataUpdateCoordinator[RunData]):
    """Owns one runner's run state and pushes snapshots to entities."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialise an idle coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{entry.data.get(CONF_RUNNER_NAME, entry.entry_id)}",
            update_interval=None,
        )
        self.entry = entry
        self.runner_name: str = entry.data.get(CONF_RUNNER_NAME, "Runner")

        self.engine = MetricsEngine()
        self.planner = WaypointPlanner()
        self.notifier = Notifier(hass, self.runner_name)
        self.live_activity = LiveActivityManager(
            hass, self.runner_name, entry.entry_id
        )
        self.history = RunHistoryStore(hass, entry.entry_id)
        self.active_store = ActiveRunStore(hass, entry.entry_id)

        self.status: RunStatus = RunStatus.IDLE
        self.mode: RunMode = RunMode.FREE
        self.selected_route: str | None = None
        self.target_distance_km: float = DEFAULT_TARGET_DISTANCE
        self.waypoint_interval_m: float = DEFAULT_WAYPOINT_INTERVAL
        self.notify_enabled: bool = True
        self.live_activity_enabled: bool = DEFAULT_LIVE_ACTIVITY
        self.high_accuracy_requested: bool = False

        self.routes: dict[str, Route] = {}
        self._route_track: RouteTrack | None = None
        self._route_progress: RouteProgress | None = None

        self._sources: list[RunSource] = []
        self._companion: CompanionSource | None = None
        self._garmin: GarminLiveTrackSource | None = None
        self._livetrack: LiveTrackSource | None = None

        self._run_id: str | None = None
        self._started_at: datetime | None = None
        self._finished_at: datetime | None = None
        self._last_summary: RunSummary | None = None
        self._history_stats = HistoryStats()

        self._live_hr: int | None = None
        self._live_cadence: int | None = None
        self._live_power: int | None = None
        self._battery_level: int | None = None
        self._battery_alerted = False
        self._stalled = False
        self._stall_alerted = False
        self._last_point_at: datetime | None = None
        # Latest raw sample from any source, kept even when no run is going, so
        # the mirror tracker can show where the runner is between runs.
        self._last_known_point: TrackPoint | None = None

        self._tick_unsub: Any = None
        self._last_save_monotonic = 0.0
        self._virtual_now: datetime | None = None
        self._replay_task: asyncio.Task[None] | None = None
        self._finishing = False

        self.data = RunData()

    # ------------------------------------------------------------------ setup

    @property
    def options(self) -> dict[str, Any]:
        """Merged options for this entry."""
        return {**self.entry.options}

    def _option(self, key: str, default: Any) -> Any:
        value = self.entry.options.get(key, self.entry.data.get(key, default))
        return default if value is None else value

    async def async_initialize(self) -> None:
        """Load stores, build sources and resume any interrupted run."""
        await self.history.async_load()
        self._history_stats = self.history.stats()
        self._load_routes()
        self.apply_options(initial=True)
        await self._async_build_sources()
        await self._async_restore_active_run()
        self.async_set_updated_data(self._build_snapshot())

    def _load_routes(self) -> None:
        """Read route metadata from entry options."""
        raw = self._option(CONF_ROUTES, []) or []
        routes: dict[str, Route] = {}
        for item in raw:
            try:
                route = Route.from_dict(item)
            except (KeyError, TypeError, ValueError):
                continue
            routes[route.slug] = route
        self.routes = routes
        if self.selected_route not in self.routes:
            self.selected_route = next(iter(self.routes), None)

    def apply_options(self, *, initial: bool = False) -> None:
        """Apply tunables and notification targets without a reload."""
        self.engine.config = MetricsConfig(
            max_accuracy=float(self._option(CONF_MAX_GPS_ACCURACY, DEFAULT_MAX_GPS_ACCURACY)),
            min_move=float(self._option(CONF_MIN_MOVE_DISTANCE, DEFAULT_MIN_MOVE_DISTANCE)),
            max_speed=float(self._option(CONF_MAX_SPEED, DEFAULT_MAX_SPEED)),
            moving_threshold=float(
                self._option(CONF_MOVING_SPEED_THRESHOLD, DEFAULT_MOVING_SPEED_THRESHOLD)
            ),
            pace_window=float(self._option(CONF_PACE_WINDOW, DEFAULT_PACE_WINDOW)),
            split_distance=float(self._option(CONF_SPLIT_DISTANCE, DEFAULT_SPLIT_DISTANCE)),
            elevation_hysteresis=float(
                self._option(CONF_ELEVATION_HYSTERESIS, DEFAULT_ELEVATION_HYSTERESIS)
            ),
            weight_kg=float(self._option(CONF_WEIGHT_KG, DEFAULT_WEIGHT_KG)),
        )
        self.engine.trust_source_distance = bool(
            self._option(CONF_TRUST_WATCH_DISTANCE, False)
        )

        legacy_services = [
            service.strip().removeprefix("notify.")
            for service in (self._option(CONF_LEGACY_NOTIFY_SERVICES, []) or [])
            if service and service.strip()
        ]
        self.notifier.update_targets(
            NotifyTargets(
                follower_entities=list(self._option(CONF_FOLLOWER_ENTITIES, []) or []),
                legacy_services=legacy_services,
                runner_entity=self._option(CONF_RUNNER_NOTIFY_ENTITY, None),
                notify_runner=bool(self._option(CONF_NOTIFY_RUNNER, True)),
            )
        )

        if initial:
            self.live_activity_enabled = bool(
                self._option(CONF_LIVE_ACTIVITY, DEFAULT_LIVE_ACTIVITY)
            )
        self._apply_live_activity_config(legacy_services)
        self._load_routes()

        if initial:
            default_mode = self._option(CONF_DEFAULT_MODE, RunMode.FREE.value)
            try:
                self.mode = RunMode(default_mode)
            except ValueError:
                self.mode = RunMode.FREE
            self.target_distance_km = float(
                self._option(CONF_DEFAULT_TARGET, DEFAULT_TARGET_DISTANCE)
            )
            self.waypoint_interval_m = float(
                self._option(CONF_WAYPOINT_INTERVAL, DEFAULT_WAYPOINT_INTERVAL)
            )

    @property
    def livetrack(self) -> LiveTrackSource | None:
        """The built-in LiveTrack source, when it is configured."""
        return self._livetrack

    def _apply_live_activity_config(self, legacy_services: list[str]) -> None:
        """Point the live activity at every phone that can show one.

        Only legacy ``notify.mobile_app_*`` services can carry the payload, so
        the targets are the legacy follower services plus the runner's own
        Companion service — the one already configured for high-accuracy mode.
        """
        services = list(legacy_services)
        runner_service = self._option(CONF_HIGH_ACCURACY_SERVICE, None)
        if runner_service:
            runner_service = str(runner_service).strip().removeprefix("notify.")
            if runner_service and runner_service not in services:
                services.append(runner_service)

        if self.live_activity_enabled and not services:
            _LOGGER.warning(
                "Live activity is on for %s but no legacy mobile_app notify service is"
                " configured. Add one under Followers, or set the Companion app"
                " service name: notify entities cannot carry a live activity",
                self.runner_name,
            )

        self.live_activity.configure(
            LiveActivityConfig(enabled=self.live_activity_enabled, services=services)
        )

    def set_live_activity_enabled(self, enabled: bool) -> None:
        """Turn the live activity on or off, taking down any current one."""
        self.live_activity_enabled = bool(enabled)
        self._apply_live_activity_config(self.notifier.targets.legacy_services)
        if not enabled and self.live_activity.active:
            self.hass.async_create_task(self.live_activity.async_end())
        elif (
            enabled
            and not self.live_activity.active
            and self.status in (RunStatus.ACTIVE, RunStatus.PAUSED)
        ):
            # Switched on mid-run: pick the run up rather than wait for the next.
            self.hass.async_create_task(self.live_activity.async_start(self.data))
        self.async_set_updated_data(self._build_snapshot())

    async def _async_build_sources(self) -> None:
        """Create and start the configured sources."""
        await self._async_teardown_sources()

        tracked = self._option(CONF_TRACKED_ENTITY, None)
        if tracked:
            self._companion = CompanionSource(
                self.hass,
                self,
                tracked_entity=tracked,
                heart_rate_entity=self._option(CONF_HEART_RATE_ENTITY, None),
                cadence_entity=self._option(CONF_CADENCE_ENTITY, None),
                battery_entity=self._option(CONF_BATTERY_ENTITY, None),
                high_accuracy_service=self._option(CONF_HIGH_ACCURACY_SERVICE, None),
                zone_auto_start=bool(self._option(CONF_ZONE_AUTO_START, False)),
            )
            self._sources.append(self._companion)

        if self._option(CONF_GARMIN_ENABLED, False):
            self._garmin = GarminLiveTrackSource(
                self.hass,
                self,
                sensor_entity=self._option(CONF_GARMIN_SENSOR, None),
                prefix=self._option(CONF_GARMIN_PREFIX, None),
                auto_start=bool(self._option(CONF_WATCH_AUTO_START, True)),
            )
            self._sources.append(self._garmin)

        if self._option(CONF_LIVETRACK_ENABLED, False):
            self._livetrack = LiveTrackSource(
                self.hass,
                self,
                runner=WATCHED_RUNNER,
                auto_start=bool(self._option(CONF_LIVETRACK_AUTO_START, True)),
            )
            self._sources.append(self._livetrack)

        for source in self._sources:
            await source.async_setup()

    async def _async_teardown_sources(self) -> None:
        """Shut down and drop all sources."""
        for source in self._sources:
            await source.async_shutdown()
        self._sources = []
        self._companion = None
        self._garmin = None

    async def async_shutdown(self) -> None:
        """Release timers, tasks and subscriptions."""
        self._cancel_tick()
        if self._replay_task and not self._replay_task.done():
            self._replay_task.cancel()
        await self._async_teardown_sources()
        await self.live_activity.async_shutdown()
        if self.status in (RunStatus.ACTIVE, RunStatus.PAUSED):
            await self._async_save_active_run(force=True)
        await super().async_shutdown()

    async def async_options_updated(self) -> None:
        """React to an options change in place."""
        self.apply_options()
        await self._async_build_sources()
        self.async_set_updated_data(self._build_snapshot())

    # ------------------------------------------------------------------ clock

    def _now(self) -> datetime:
        """Current time, honouring a GPX replay's virtual clock."""
        return self._virtual_now or dt_util.utcnow()

    # ------------------------------------------------------------- lifecycle

    async def async_start_run(
        self,
        *,
        mode: RunMode | str | None = None,
        route: str | None = None,
        target_distance_km: float | None = None,
        notify: bool | None = None,
        trigger: str = "manual",
    ) -> None:
        """Start a run, replacing any finished one."""
        if self.status in (RunStatus.ACTIVE, RunStatus.PAUSED):
            _LOGGER.debug("Start requested by %s but a run is already active", trigger)
            return

        if mode is not None:
            self.mode = RunMode(mode)
        if route is not None:
            self.selected_route = route
        if target_distance_km is not None:
            self.target_distance_km = float(target_distance_km)
        if notify is not None:
            self.notify_enabled = bool(notify)

        self._route_track = None
        self._route_progress = None
        if self.mode is RunMode.GPX and not await self._async_load_selected_route():
            _LOGGER.error(
                "Cannot start a GPX run: route %s is unavailable", self.selected_route
            )
            return

        now = self._now()
        self.engine.start(now)
        self.planner.configure(self._target_distance_m(), self.waypoint_interval_m or None)
        self._run_id = now.strftime("%Y%m%dT%H%M%S")
        self._started_at = now
        self._finished_at = None
        self._stalled = False
        self._stall_alerted = False
        self._battery_alerted = False
        self._last_point_at = None
        self._finishing = False
        self.status = RunStatus.ACTIVE

        self._start_tick()
        snapshot = self._build_snapshot()
        self.async_set_updated_data(snapshot)

        for source in self._sources:
            await source.async_on_run_started()

        self.hass.bus.async_fire(
            EVENT_RUN_STARTED,
            {
                "entry_id": self.entry.entry_id,
                "runner": self.runner_name,
                "run_id": self._run_id,
                "mode": self.mode.value,
                "route": self.selected_route if self.mode is RunMode.GPX else None,
                "target_distance_m": self._target_distance_m(),
                "trigger": trigger,
            },
        )
        if self.notify_enabled:
            await self.notifier.async_send(start_message(self.hass, snapshot))
        await self.live_activity.async_start(snapshot)
        await self._async_save_active_run(force=True)

    async def async_pause_run(self) -> None:
        """Pause the active run."""
        if self.status is not RunStatus.ACTIVE:
            return
        self.engine.pause(self._now())
        self.status = RunStatus.PAUSED
        self.async_set_updated_data(self._build_snapshot())
        self.hass.bus.async_fire(
            EVENT_RUN_PAUSED, {"entry_id": self.entry.entry_id, "run_id": self._run_id}
        )
        await self.live_activity.async_update(self.data, force=True)
        await self._async_save_active_run(force=True)

    async def async_resume_run(self) -> None:
        """Resume a paused run."""
        if self.status is not RunStatus.PAUSED:
            return
        self.engine.resume(self._now())
        self.status = RunStatus.ACTIVE
        self._stalled = False
        self._stall_alerted = False
        self.async_set_updated_data(self._build_snapshot())
        self.hass.bus.async_fire(
            EVENT_RUN_RESUMED, {"entry_id": self.entry.entry_id, "run_id": self._run_id}
        )
        await self.live_activity.async_update(self.data, force=True)
        await self._async_save_active_run(force=True)

    async def async_toggle_pause(self) -> None:
        """Pause or resume, whichever applies."""
        if self.status is RunStatus.ACTIVE:
            await self.async_pause_run()
        elif self.status is RunStatus.PAUSED:
            await self.async_resume_run()

    async def async_lap(self) -> None:
        """Close the current split manually."""
        if self.status not in (RunStatus.ACTIVE, RunStatus.PAUSED):
            return
        split = self.engine.add_manual_lap(self._now())
        if split is None:
            return
        self.async_set_updated_data(self._build_snapshot())
        self.hass.bus.async_fire(
            EVENT_RUN_LAP,
            {
                "entry_id": self.entry.entry_id,
                "run_id": self._run_id,
                **split.to_dict(),
            },
        )

    async def async_stop_run(self, *, reason: str = "manual") -> RunSummary | None:
        """Finish the run, persist it and notify."""
        if self.status not in (RunStatus.ACTIVE, RunStatus.PAUSED) or self._finishing:
            return None
        self._finishing = True
        try:
            return await self._async_finish(reason)
        finally:
            self._finishing = False

    async def _async_finish(self, reason: str) -> RunSummary:
        """Do the work of finishing a run."""
        self._cancel_tick()

        now = self._now()
        if self.engine.is_paused:
            self.engine.resume(now)
        summary = await self._async_build_summary(now, reason)

        self.status = RunStatus.FINISHED
        self._finished_at = now
        self._last_summary = summary

        for source in self._sources:
            await source.async_on_run_finished()

        await self.history.async_add(summary)
        self._history_stats = self.history.stats()
        await self.active_store.async_clear()

        self.async_set_updated_data(self._build_snapshot())
        self.hass.bus.async_fire(
            EVENT_RUN_FINISHED,
            {
                "entry_id": self.entry.entry_id,
                "runner": self.runner_name,
                "run_id": summary.run_id,
                "reason": reason,
                "distance_m": round(summary.distance_m, 1),
                "elapsed_s": round(summary.elapsed_s, 1),
                "moving_s": round(summary.moving_s, 1),
                "avg_pace_s_per_km": summary.avg_pace_s_per_km,
                "avg_heart_rate": summary.avg_heart_rate,
                "max_heart_rate": summary.max_heart_rate,
                "elevation_gain_m": round(summary.elevation_gain_m, 1),
                "gpx_path": summary.gpx_path,
            },
        )
        if self.notify_enabled:
            await self.notifier.async_send(finish_message(self.hass, summary))
        await self.live_activity.async_finish(self.data, summary)
        return summary

    async def _async_build_summary(self, now: datetime, reason: str) -> RunSummary:
        """Assemble the finished-run record and write its GPX."""
        engine = self.engine
        gpx_path: str | None = None
        if engine.track:
            runs_dir = Path(self.hass.config.path(DATA_DIR, RUNS_SUBDIR))
            filename = f"{self.entry.entry_id[:8]}_{self._run_id}.gpx"
            target = runs_dir / filename
            name = f"{self.runner_name} — {self._run_id}"
            try:
                await self.hass.async_add_executor_job(
                    partial(
                        write_run_gpx,
                        target,
                        engine.track,
                        name=name,
                        started_at=self._started_at or now,
                    )
                )
                gpx_path = str(target)
            except OSError as err:
                _LOGGER.error("Could not write run GPX to %s: %s", target, err)

        return RunSummary(
            run_id=self._run_id or now.strftime("%Y%m%dT%H%M%S"),
            runner=self.runner_name,
            mode=self.mode.value,
            route=self.selected_route if self.mode is RunMode.GPX else None,
            started_at=self._started_at or now,
            finished_at=now,
            distance_m=engine.distance_m,
            elapsed_s=engine.elapsed_s(now),
            moving_s=engine.moving_s,
            avg_pace_s_per_km=engine.average_pace_s_per_km(now),
            avg_speed_ms=engine.average_speed_ms(now),
            avg_heart_rate=engine.average_heart_rate,
            max_heart_rate=engine.max_heart_rate,
            avg_cadence=engine.average_cadence,
            elevation_gain_m=engine.elevation_gain_m,
            calories=engine.calories,
            time_to_5k_s=engine.mark_times.get("5k"),
            time_to_10k_s=engine.mark_times.get("10k"),
            splits=list(engine.splits),
            gpx_path=gpx_path,
            simplified_track=engine.simplified_track(THUMBNAIL_POINTS),
        )

    # --------------------------------------------------------------- the tick

    def _start_tick(self) -> None:
        """Begin the recompute timer. Idle instances run no timer at all."""
        if self._tick_unsub is not None:
            return
        self._tick_unsub = async_track_time_interval(
            self.hass, self._async_tick, timedelta(seconds=TICK_INTERVAL)
        )

    def _cancel_tick(self) -> None:
        """Stop the recompute timer."""
        if self._tick_unsub is not None:
            self._tick_unsub()
            self._tick_unsub = None

    async def _async_tick(self, _now: datetime) -> None:
        """Advance time-based metrics, sample vitals and run safety checks."""
        if self.status is RunStatus.ACTIVE:
            self.engine.absorb_vitals(self._live_hr, self._live_cadence)

        now = self._now()
        snapshot = self._build_snapshot()
        self.async_set_updated_data(snapshot)

        if self.status is not RunStatus.ACTIVE:
            return

        await self.live_activity.async_update(snapshot)

        if await self._async_check_target_reached(snapshot):
            return
        await self._async_check_stall(now, snapshot)

    def _target_reached(self, snapshot: RunData) -> bool:
        """Whether a bounded run has covered its target distance."""
        if self.mode is RunMode.FREE or snapshot.remaining_m is None:
            return False
        return snapshot.remaining_m <= 0

    async def _async_check_target_reached(self, snapshot: RunData) -> bool:
        """Backstop for the target check, in case no point triggered it."""
        if not self._target_reached(snapshot):
            return False
        await self.async_stop_run(reason="target_reached")
        return True

    async def _async_check_stall(self, now: datetime, snapshot: RunData) -> None:
        """Alert followers when the runner, or the tracking, stops."""
        timeout = float(self._option(CONF_STALL_TIMEOUT, DEFAULT_STALL_TIMEOUT))
        stall_distance = float(self._option(CONF_STALL_DISTANCE, DEFAULT_STALL_DISTANCE))
        auto_stop = float(self._option(CONF_AUTO_STOP_TIMEOUT, DEFAULT_AUTO_STOP_TIMEOUT))

        moved_stall = self.engine.stalled_for(now, stall_distance)
        reference = self._last_point_at or self._started_at or now
        silence = max(0.0, (now - reference).total_seconds())
        stalled_for = max(moved_stall, silence)

        if stalled_for < timeout:
            if self._stalled:
                self._stalled = False
                self._stall_alerted = False
                self.async_set_updated_data(self._build_snapshot())
                await self.live_activity.async_update(self.data, force=True)
            return

        if not self._stalled:
            self._stalled = True
            self.async_set_updated_data(self._build_snapshot())
            await self.live_activity.async_update(self.data, force=True)

        if not self._stall_alerted:
            self._stall_alerted = True
            self.hass.bus.async_fire(
                EVENT_RUN_STALLED,
                {
                    "entry_id": self.entry.entry_id,
                    "run_id": self._run_id,
                    "stalled_s": round(stalled_for, 1),
                    "no_data": silence >= timeout,
                },
            )
            if self.notify_enabled:
                await self.notifier.async_send(
                    stall_message(self.hass, snapshot, stalled_for)
                )

        if stalled_for >= auto_stop:
            _LOGGER.info("Auto-stopping run after %.0fs without movement", stalled_for)
            await self.async_stop_run(reason="stalled")

    # ----------------------------------------------------------- source sink

    @callback
    def handle_point(self, point: TrackPoint) -> None:
        """Fold a source sample into the run."""
        # Remember where the runner is whatever the run state. Without this the
        # mirror tracker sits at "unknown" until a run starts, even though the
        # phone has been reporting its position all along.
        self._last_known_point = point

        if self.status is not RunStatus.ACTIVE:
            self.async_set_updated_data(self._build_snapshot())
            return

        result = self.engine.add_point(point)
        if result.accepted or result.reason == REJECT_JITTER:
            self._last_point_at = point.timestamp

        if result.accepted and self._route_progress is not None:
            self._route_progress.update(point.latitude, point.longitude)

        waypoints = (
            self.planner.reached(self._progress_distance_m())
            if result.accepted
            else []
        )

        snapshot = self._build_snapshot()
        self.async_set_updated_data(snapshot)

        if waypoints:
            self.hass.async_create_task(
                self._async_handle_waypoints(snapshot, waypoints)
            )
        if result.accepted:
            # Finish on the point that crosses the line rather than waiting for
            # the next tick, so the summary lands while the runner is stopping.
            # Tasks run in creation order, so the final waypoint is sent first.
            if self._target_reached(snapshot):
                self.hass.async_create_task(
                    self.async_stop_run(reason="target_reached")
                )
            else:
                self.hass.async_create_task(self._async_save_active_run())

    @callback
    def handle_vitals(
        self,
        heart_rate: int | None = None,
        cadence: int | None = None,
        power: int | None = None,
    ) -> None:
        """Cache the live vitals; the tick samples them into the averages."""
        changed = False
        if heart_rate is not None and heart_rate != self._live_hr:
            self._live_hr = heart_rate
            changed = True
        if cadence is not None and cadence != self._live_cadence:
            self._live_cadence = cadence
            changed = True
        if power is not None and power != self._live_power:
            self._live_power = power
            changed = True
        if changed:
            self.async_set_updated_data(self._build_snapshot())

    @callback
    def handle_battery(self, level: int) -> None:
        """Track the phone battery and warn followers once when it gets low."""
        self._battery_level = level
        threshold = int(self._option(CONF_BATTERY_THRESHOLD, DEFAULT_BATTERY_THRESHOLD))
        if (
            self.status is RunStatus.ACTIVE
            and not self._battery_alerted
            and level <= threshold
        ):
            self._battery_alerted = True
            if self.notify_enabled:
                self.hass.async_create_task(
                    self.notifier.async_send(
                        battery_message(self.hass, self.data, level)
                    )
                )

    async def async_source_start_request(
        self, source: str, context: dict[str, Any] | None = None
    ) -> None:
        """A source (watch button, zone heuristic) asks to start a run."""
        _LOGGER.info("Run start requested by %s: %s", source, context or {})
        await self.async_start_run(trigger=source)

    async def async_source_stop_request(self, source: str) -> None:
        """A source asks to finish the run."""
        _LOGGER.info("Run stop requested by %s", source)
        await self.async_stop_run(reason=source)

    async def _async_handle_waypoints(
        self, snapshot: RunData, waypoints: list[Waypoint]
    ) -> None:
        """Fire events and send follower updates for reached milestones."""
        for waypoint in waypoints:
            self.hass.bus.async_fire(
                EVENT_RUN_WAYPOINT,
                {
                    "entry_id": self.entry.entry_id,
                    "run_id": self._run_id,
                    "kind": waypoint.kind,
                    "distance_m": round(waypoint.distance_m, 1),
                    "eta": snapshot.eta.isoformat() if snapshot.eta else None,
                    "remaining_m": (
                        round(snapshot.remaining_m, 1)
                        if snapshot.remaining_m is not None
                        else None
                    ),
                    "pace_s_per_km": snapshot.current_pace_s_per_km,
                    "heart_rate": snapshot.heart_rate,
                },
            )
            if self.notify_enabled:
                await self.notifier.async_send(
                    waypoint_message(self.hass, snapshot, waypoint)
                )

        # A milestone is worth a push of its own, rather than waiting out the
        # update interval with stale numbers on the Lock Screen.
        await self.live_activity.async_update(snapshot, force=True)

    # ------------------------------------------------------------- settings

    async def async_set_mode(self, mode: RunMode | str) -> None:
        """Change the run mode (ignored while a run is in progress)."""
        if self.status in (RunStatus.ACTIVE, RunStatus.PAUSED):
            return
        self.mode = RunMode(mode)
        if self.mode is RunMode.GPX:
            await self._async_load_selected_route()
        self.async_set_updated_data(self._build_snapshot())

    async def async_set_route(self, slug: str) -> None:
        """Select a route by slug."""
        if slug not in self.routes:
            return
        self.selected_route = slug
        if self.mode is RunMode.GPX and self.status is not RunStatus.ACTIVE:
            await self._async_load_selected_route()
        self.async_set_updated_data(self._build_snapshot())

    @callback
    def set_target_distance_km(self, value: float) -> None:
        """Set the distance target in kilometres."""
        self.target_distance_km = float(value)
        self.async_set_updated_data(self._build_snapshot())

    @callback
    def set_waypoint_interval_m(self, value: float) -> None:
        """Set the waypoint interval in metres (0 = auto)."""
        self.waypoint_interval_m = float(value)
        self.async_set_updated_data(self._build_snapshot())

    @callback
    def set_notify_enabled(self, enabled: bool) -> None:
        """Enable or mute follower notifications."""
        self.notify_enabled = enabled
        self.notifier.enabled = enabled
        self.async_set_updated_data(self._build_snapshot())

    async def async_set_high_accuracy(self, enabled: bool) -> None:
        """Toggle the Companion app's high-accuracy location mode."""
        self.high_accuracy_requested = enabled
        if self._companion is not None:
            await self._companion.async_set_high_accuracy(enabled)
        self.async_set_updated_data(self._build_snapshot())

    # --------------------------------------------------------------- routes

    def _routes_dir(self) -> Path:
        """Directory holding imported GPX routes."""
        return Path(self.hass.config.path(DATA_DIR, ROUTES_SUBDIR))

    async def _async_load_selected_route(self) -> bool:
        """Load the selected route's geometry and reset progress."""
        route = self.routes.get(self.selected_route or "")
        if route is None:
            self._route_track = None
            self._route_progress = None
            return False
        try:
            track = await self.hass.async_add_executor_job(
                load_route, self._routes_dir(), route
            )
        except (RouteError, OSError) as err:
            _LOGGER.error("Could not load route %s: %s", route.slug, err)
            self._route_track = None
            self._route_progress = None
            return False
        self._route_track = track
        self._route_progress = RouteProgress(track)
        return True

    async def async_import_route(
        self, source_path: Path, *, name: str | None = None
    ) -> Route:
        """Validate and store a GPX route, then register it in options."""
        track = await self.hass.async_add_executor_job(
            partial(import_route_file, source_path, self._routes_dir(), name=name)
        )
        routes = [route.to_dict() for route in self.routes.values()]
        routes.append(track.route.to_dict())
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, CONF_ROUTES: routes}
        )
        return track.route

    async def async_import_uploaded_route(
        self, file_id: str, *, name: str | None = None, register: bool = True
    ) -> Route:
        """Import a route from a config-flow or service file upload.

        ``process_uploaded_file`` deletes the temporary file when its context
        exits, so parsing and copying both happen inside the executor job.
        Pass ``register=False`` from an options flow, which writes the options
        itself when the flow finishes.
        """
        from homeassistant.components.file_upload import (
            process_uploaded_file,
        )

        routes_dir = self._routes_dir()

        def _import() -> Route:
            with process_uploaded_file(self.hass, file_id) as path:
                return import_route_file(path, routes_dir, name=name).route

        route = await self.hass.async_add_executor_job(_import)
        if register:
            routes = [item.to_dict() for item in self.routes.values()]
            routes.append(route.to_dict())
            self.hass.config_entries.async_update_entry(
                self.entry, options={**self.entry.options, CONF_ROUTES: routes}
            )
        return route

    def route_options_with(self, route: Route) -> list[dict[str, Any]]:
        """Current routes plus ``route``, as stored in options."""
        return [item.to_dict() for item in self.routes.values()] + [route.to_dict()]

    def route_options_without(self, slugs: set[str]) -> list[dict[str, Any]]:
        """Current routes minus ``slugs``, as stored in options."""
        return [
            item.to_dict() for item in self.routes.values() if item.slug not in slugs
        ]

    async def async_delete_route_file_only(self, slug: str) -> bool:
        """Delete a route's GPX file without touching entry options."""
        route = self.routes.get(slug)
        if route is None:
            return False
        await self.hass.async_add_executor_job(
            delete_route_file, self._routes_dir(), route
        )
        return True

    async def async_delete_route(self, slug: str) -> bool:
        """Remove a stored route, file and registration both."""
        if not await self.async_delete_route_file_only(slug):
            return False
        self.hass.config_entries.async_update_entry(
            self.entry,
            options={
                **self.entry.options,
                CONF_ROUTES: self.route_options_without({slug}),
            },
        )
        return True

    # ---------------------------------------------------------- replay (dev)

    async def async_replay_gpx(
        self,
        path: Path,
        *,
        speed_multiplier: float = 10.0,
        inject_heart_rate: bool = True,
    ) -> None:
        """Replay a GPX as synthetic samples, for testing without running.

        Uses the GPX's own timestamps as the engine's clock, so distance, pace
        and splits come out exactly as they would on the road; only wall-clock
        sleeping is compressed by ``speed_multiplier``.
        """
        if self._replay_task and not self._replay_task.done():
            _LOGGER.warning("A replay is already running")
            return
        track = await self.hass.async_add_executor_job(parse_gpx, path)
        self._replay_task = self.hass.async_create_task(
            self._async_run_replay(track, speed_multiplier, inject_heart_rate)
        )

    async def _async_run_replay(
        self, track: RouteTrack, multiplier: float, inject_hr: bool
    ) -> None:
        """Feed a parsed GPX through the pipeline on a virtual clock."""
        multiplier = max(1.0, multiplier)
        points = track.points
        if len(points) < 2:
            return

        # Synthesise timestamps when the file has none.
        start = dt_util.utcnow()
        timestamps: list[datetime] = []
        cumulative = track.cumulative
        for index in range(len(points)):
            offset = (cumulative[index] / 1000.0) * REPLAY_FALLBACK_PACE_S_PER_KM
            timestamps.append(start + timedelta(seconds=offset))

        try:
            self._virtual_now = timestamps[0]
            if self.status is not RunStatus.ACTIVE:
                await self.async_start_run(trigger="replay")

            for index, (lat, lon, elevation) in enumerate(points):
                self._virtual_now = timestamps[index]
                heart_rate = None
                if inject_hr:
                    # A plausible drift so HR entities and averages exercise.
                    heart_rate = int(140 + 20 * (index / max(1, len(points) - 1)))
                self.handle_vitals(heart_rate=heart_rate)
                self.handle_point(
                    TrackPoint(
                        timestamp=timestamps[index],
                        latitude=lat,
                        longitude=lon,
                        altitude=elevation,
                        accuracy=5.0,
                        heart_rate=heart_rate,
                        source="replay",
                    )
                )
                if self.status is RunStatus.ACTIVE:
                    self.engine.absorb_vitals(heart_rate, None)
                else:
                    break
                if index + 1 < len(timestamps):
                    gap = (timestamps[index + 1] - timestamps[index]).total_seconds()
                    await asyncio.sleep(min(REPLAY_MAX_SLEEP, gap / multiplier))

            if self.status is RunStatus.ACTIVE:
                await self.async_stop_run(reason="replay_complete")
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("GPX replay failed")
        finally:
            self._virtual_now = None

    # ------------------------------------------------------------ snapshots

    def _target_distance_m(self) -> float | None:
        """The run's finish-line distance, if it has one."""
        if self.mode is RunMode.GPX:
            return self._route_track.length_m if self._route_track else None
        if self.mode is RunMode.DISTANCE:
            return self.target_distance_km * 1000.0
        return None

    def _progress_distance_m(self) -> float:
        """Distance used for milestones: along the route in GPX mode."""
        if self.mode is RunMode.GPX and self._route_progress is not None:
            return self._route_progress.distance_along_m
        return self.engine.distance_m

    def _build_snapshot(self) -> RunData:
        """Compose the entity-facing snapshot from current engine state."""
        now = self._now()
        engine = self.engine
        running = self.status in (RunStatus.ACTIVE, RunStatus.PAUSED)

        target = self._target_distance_m()
        remaining: float | None = None
        progress: float | None = None
        if self.mode is RunMode.GPX and self._route_progress is not None:
            remaining = self._route_progress.remaining_m
            progress = self._route_progress.progress_pct
        elif target:
            remaining = max(0.0, target - engine.distance_m)
            progress = min(100.0, 100.0 * engine.distance_m / target) if target else None

        current_speed = engine.current_speed_ms(now) if running else None
        avg_speed = engine.average_speed_ms(now)
        pace_for_eta = pace_from_speed(current_speed) or engine.average_pace_s_per_km(now)

        eta: datetime | None = None
        remaining_s: float | None = None
        if running and remaining is not None and pace_for_eta:
            remaining_s = (remaining / 1000.0) * pace_for_eta
            eta = now + timedelta(seconds=remaining_s)

        # During a run the filtered point wins, so the trail stays clean; the
        # raw sample is the fallback before the first point is accepted and
        # between runs.
        position = engine.last_point or self._last_known_point
        route = self.routes.get(self.selected_route or "")

        return RunData(
            status=self.status,
            mode=self.mode,
            route=self.selected_route,
            route_name=route.name if route else None,
            run_id=self._run_id,
            started_at=self._started_at,
            finished_at=self._finished_at,
            distance_m=engine.distance_m,
            target_distance_m=target,
            remaining_m=remaining,
            progress_pct=progress,
            elapsed_s=engine.elapsed_s(now) if self._started_at else 0.0,
            moving_s=engine.moving_s,
            current_speed_ms=current_speed,
            avg_speed_ms=avg_speed,
            current_pace_s_per_km=pace_from_speed(current_speed),
            avg_pace_s_per_km=engine.average_pace_s_per_km(now),
            last_split_pace_s_per_km=engine.last_split_pace_s_per_km,
            # A live reading is shown whenever there is one, run or no run: the
            # sensor is there to report the runner's heart rate, and withholding
            # a value we already have reads as a broken entity.
            heart_rate=self._live_hr if self._live_hr is not None else engine.heart_rate,
            avg_heart_rate=engine.average_heart_rate,
            max_heart_rate=engine.max_heart_rate,
            cadence=(
                self._live_cadence if self._live_cadence is not None else engine.cadence
            ),
            power=self._live_power,
            elevation_gain_m=engine.elevation_gain_m,
            calories=engine.calories,
            eta=eta,
            remaining_s=remaining_s,
            latitude=position.latitude if position else None,
            longitude=position.longitude if position else None,
            gps_accuracy=position.accuracy if position else None,
            altitude=position.altitude if position else None,
            last_point_at=self._last_point_at,
            stalled=self._stalled,
            point_count=len(engine.track),
            rejected_points=engine.rejected_points,
            active_sources=[
                source.name for source in self._sources if source.available
            ],
            splits=list(engine.splits),
            waypoint_interval_m=self.planner.interval_m,
            next_waypoint_m=self.planner.next_mark_m if running else None,
            history=self._history_stats,
            last_summary=self._last_summary,
        )

    async def _async_update_data(self) -> RunData:
        """Required by DataUpdateCoordinator; this integration is push-driven."""
        return self._build_snapshot()

    # --------------------------------------------------------- persistence

    async def _async_save_active_run(self, *, force: bool = False) -> None:
        """Persist the in-flight run, debounced."""
        if self.status not in (RunStatus.ACTIVE, RunStatus.PAUSED):
            return
        now = time.monotonic()
        if not force and (now - self._last_save_monotonic) < STATE_SAVE_DEBOUNCE:
            return
        self._last_save_monotonic = now
        await self.active_store.async_save(
            {
                "run_id": self._run_id,
                "status": self.status.value,
                "mode": self.mode.value,
                "route": self.selected_route,
                "target_distance_km": self.target_distance_km,
                "waypoint_interval_m": self.waypoint_interval_m,
                "notify_enabled": self.notify_enabled,
                "engine": self.engine.to_dict(),
                "planner": self.planner.to_dict(),
                "live_hr": self._live_hr,
                "live_cadence": self._live_cadence,
                "battery_alerted": self._battery_alerted,
            }
        )

    async def _async_restore_active_run(self) -> None:
        """Resume a run that was in progress when Home Assistant stopped."""
        data = await self.active_store.async_load()
        if not data:
            return
        status = data.get("status")
        if status not in (RunStatus.ACTIVE.value, RunStatus.PAUSED.value):
            await self.active_store.async_clear()
            return

        try:
            self.mode = RunMode(data.get("mode", RunMode.FREE.value))
        except ValueError:
            self.mode = RunMode.FREE
        self.selected_route = data.get("route")
        self.target_distance_km = float(
            data.get("target_distance_km", self.target_distance_km)
        )
        self.waypoint_interval_m = float(
            data.get("waypoint_interval_m", self.waypoint_interval_m)
        )
        self.notify_enabled = bool(data.get("notify_enabled", True))

        if not self.engine.restore(data.get("engine") or {}):
            await self.active_store.async_clear()
            return
        self.planner.restore(data.get("planner") or {})
        self._run_id = data.get("run_id")
        self._started_at = self.engine.started_at
        self._live_hr = data.get("live_hr")
        self._live_cadence = data.get("live_cadence")
        self._battery_alerted = bool(data.get("battery_alerted", False))
        self._last_point_at = (
            self.engine.track[-1].timestamp if self.engine.track else None
        )
        self.status = RunStatus(status)

        if self.mode is RunMode.GPX and await self._async_load_selected_route():
            await self.hass.async_add_executor_job(self._replay_route_progress)

        self._start_tick()
        _LOGGER.info(
            "Resumed interrupted run %s at %.2f km",
            self._run_id,
            self.engine.distance_m / 1000.0,
        )

    def _replay_route_progress(self) -> None:
        """Re-advance route progress over the restored track. Blocking."""
        if self._route_progress is None:
            return
        for point in self.engine.track[::5]:
            self._route_progress.update(point.latitude, point.longitude)
