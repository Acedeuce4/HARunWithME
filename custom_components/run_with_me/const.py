"""Constants for the RunWithMe integration."""

from __future__ import annotations

from enum import StrEnum
from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "run_with_me"

PLATFORMS: Final[list[Platform]] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.DEVICE_TRACKER,
    Platform.IMAGE,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


class RunMode(StrEnum):
    """How a run is bounded."""

    FREE = "free"
    DISTANCE = "distance"
    GPX = "gpx"


class RunStatus(StrEnum):
    """Lifecycle of a run."""

    IDLE = "idle"
    ACTIVE = "active"
    PAUSED = "paused"
    FINISHED = "finished"


# --- Config entry data keys -------------------------------------------------

CONF_RUNNER_NAME: Final = "runner_name"
CONF_TRACKED_ENTITY: Final = "tracked_entity"

CONF_FOLLOWER_ENTITIES: Final = "follower_entities"
CONF_LEGACY_NOTIFY_SERVICES: Final = "legacy_notify_services"
CONF_NOTIFY_RUNNER: Final = "notify_runner"
CONF_RUNNER_NOTIFY_ENTITY: Final = "runner_notify_entity"
CONF_LIVE_ACTIVITY: Final = "live_activity"

CONF_HEART_RATE_ENTITY: Final = "heart_rate_entity"
CONF_CADENCE_ENTITY: Final = "cadence_entity"
CONF_BATTERY_ENTITY: Final = "battery_entity"

CONF_GARMIN_ENABLED: Final = "garmin_enabled"
CONF_GARMIN_PREFIX: Final = "garmin_prefix"
CONF_GARMIN_SENSOR: Final = "garmin_sensor_entity"
CONF_TRUST_WATCH_DISTANCE: Final = "trust_watch_distance"
CONF_WATCH_AUTO_START: Final = "watch_auto_start"

CONF_LIVETRACK_ENABLED: Final = "livetrack_enabled"
CONF_LIVETRACK_AUTO_START: Final = "livetrack_auto_start"

CONF_ZONE_AUTO_START: Final = "zone_auto_start"
CONF_HIGH_ACCURACY_SERVICE: Final = "high_accuracy_notify_service"

# --- Options keys -----------------------------------------------------------

CONF_MAX_GPS_ACCURACY: Final = "max_gps_accuracy"
CONF_MIN_MOVE_DISTANCE: Final = "min_move_distance"
CONF_MAX_SPEED: Final = "max_speed"
CONF_MOVING_SPEED_THRESHOLD: Final = "moving_speed_threshold"
CONF_PACE_WINDOW: Final = "pace_window"
CONF_SPLIT_DISTANCE: Final = "split_distance"
CONF_ELEVATION_HYSTERESIS: Final = "elevation_hysteresis"

CONF_WAYPOINT_INTERVAL: Final = "waypoint_interval"
CONF_STALL_TIMEOUT: Final = "stall_timeout"
CONF_STALL_DISTANCE: Final = "stall_distance"
CONF_AUTO_STOP_TIMEOUT: Final = "auto_stop_timeout"
CONF_BATTERY_THRESHOLD: Final = "battery_threshold"

CONF_DEFAULT_MODE: Final = "default_mode"
CONF_DEFAULT_TARGET: Final = "default_target_distance"
CONF_ROUTES: Final = "routes"
CONF_WEIGHT_KG: Final = "weight_kg"

# --- Defaults ---------------------------------------------------------------

DEFAULT_MAX_GPS_ACCURACY: Final = 30.0  # metres
DEFAULT_MIN_MOVE_DISTANCE: Final = 5.0  # metres
DEFAULT_MAX_SPEED: Final = 10.0  # m/s, ~36 km/h
DEFAULT_MOVING_SPEED_THRESHOLD: Final = 0.5  # m/s
DEFAULT_PACE_WINDOW: Final = 500.0  # metres
DEFAULT_SPLIT_DISTANCE: Final = 1000.0  # metres
DEFAULT_ELEVATION_HYSTERESIS: Final = 3.0  # metres

DEFAULT_WAYPOINT_INTERVAL: Final = 0.0  # 0 = auto-scale from target distance
DEFAULT_STALL_TIMEOUT: Final = 300  # seconds
DEFAULT_STALL_DISTANCE: Final = 20.0  # metres
DEFAULT_AUTO_STOP_TIMEOUT: Final = 1200  # seconds
DEFAULT_BATTERY_THRESHOLD: Final = 15  # percent
DEFAULT_LIVE_ACTIVITY: Final = False

DEFAULT_TARGET_DISTANCE: Final = 10.0  # km
DEFAULT_WEIGHT_KG: Final = 70.0

TICK_INTERVAL: Final = 5  # seconds between recomputes during a run
STATE_SAVE_DEBOUNCE: Final = 10  # seconds between active-run persists

# --- Events -----------------------------------------------------------------

EVENT_RUN_STARTED: Final = "run_with_me_started"
EVENT_RUN_PAUSED: Final = "run_with_me_paused"
EVENT_RUN_RESUMED: Final = "run_with_me_resumed"
EVENT_RUN_WAYPOINT: Final = "run_with_me_waypoint"
EVENT_RUN_LAP: Final = "run_with_me_lap"
EVENT_RUN_STALLED: Final = "run_with_me_stalled"
EVENT_RUN_FINISHED: Final = "run_with_me_finished"

# Events emitted by the optional ha-garmin-livetrack-monitor integration.
GARMIN_EVENT_STARTED: Final = "garmin_livetrack_activity_started"
GARMIN_EVENT_DETECTED: Final = "garmin_livetrack_activity_detected"
GARMIN_EVENT_POINT: Final = "garmin_livetrack_point_received"
GARMIN_EVENT_ENDED: Final = "garmin_livetrack_activity_ended"

# --- Services ---------------------------------------------------------------

SERVICE_START_RUN: Final = "start_run"
SERVICE_STOP_RUN: Final = "stop_run"
SERVICE_PAUSE_RUN: Final = "pause_run"
SERVICE_RESUME_RUN: Final = "resume_run"
SERVICE_LAP: Final = "lap"
SERVICE_IMPORT_ROUTE: Final = "import_route"
SERVICE_DELETE_RUN: Final = "delete_run"
SERVICE_REPLAY_GPX: Final = "replay_gpx"
SERVICE_GENERATE_DASHBOARD: Final = "generate_dashboard"

ATTR_MODE: Final = "mode"
ATTR_ROUTE: Final = "route"
ATTR_TARGET_DISTANCE: Final = "target_distance"
ATTR_NOTIFY: Final = "notify"
ATTR_FILE: Final = "file"
ATTR_SPEED_MULTIPLIER: Final = "speed_multiplier"
ATTR_INJECT_HR: Final = "inject_heart_rate"
ATTR_RUN_ID: Final = "run_id"
ATTR_NAME: Final = "name"

# --- Storage / filesystem ---------------------------------------------------

STORAGE_VERSION: Final = 1
STORAGE_KEY_HISTORY: Final = "run_with_me.{entry_id}.history"
STORAGE_KEY_ACTIVE: Final = "run_with_me.{entry_id}.active"

DATA_DIR: Final = "run_with_me"
ROUTES_SUBDIR: Final = "routes"
RUNS_SUBDIR: Final = "runs"

MAX_HISTORY_RUNS: Final = 500
MAX_TRACK_POINTS: Final = 20000  # hard cap per run, protects memory
THUMBNAIL_POINTS: Final = 400  # simplified track kept for the image entity

PR_DISTANCES: Final = {"5k": 5000.0, "10k": 10000.0}
