"""Diagnostics for RunWithMe."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import RunWithMeConfigEntry

# Positions and tracks identify where the user lives and runs; never include
# them in a diagnostics download that is meant to be pasted into an issue.
TO_REDACT = {
    "latitude",
    "longitude",
    "simplified_track",
    "bounds",
    "gpx_path",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: RunWithMeConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    data = coordinator.data

    snapshot = {
        "status": data.status.value,
        "mode": data.mode.value,
        "route": data.route,
        "distance_m": round(data.distance_m, 1),
        "target_distance_m": data.target_distance_m,
        "remaining_m": data.remaining_m,
        "elapsed_s": round(data.elapsed_s, 1),
        "moving_s": round(data.moving_s, 1),
        "current_pace_s_per_km": data.current_pace_s_per_km,
        "avg_pace_s_per_km": data.avg_pace_s_per_km,
        "heart_rate": data.heart_rate,
        "avg_heart_rate": data.avg_heart_rate,
        "elevation_gain_m": round(data.elevation_gain_m, 1),
        "point_count": data.point_count,
        "rejected_points": data.rejected_points,
        "stalled": data.stalled,
        "active_sources": data.active_sources,
        "split_count": len(data.splits),
        "waypoint_interval_m": data.waypoint_interval_m,
    }

    return {
        "entry": {
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": async_redact_data(dict(entry.options), TO_REDACT),
        },
        "run": snapshot,
        "metrics_config": asdict(coordinator.engine.config),
        "trust_source_distance": coordinator.engine.trust_source_distance,
        # The two reasons a live activity silently does nothing are "switched
        # off" and "nowhere to send it", so both are spelled out here.
        "live_activity": {
            "switch_on": coordinator.live_activity_enabled,
            "targets": coordinator.live_activity.config.services,
            "can_push": coordinator.live_activity.enabled,
            "showing": coordinator.live_activity.active,
        },
        # Whether the LiveTrack chain got as far as a session is the first
        # thing worth knowing when the watch button does nothing.
        "livetrack": {
            "enabled": coordinator.livetrack is not None,
            "listening": coordinator.livetrack.available
            if coordinator.livetrack
            else False,
            "following_session": bool(
                coordinator.livetrack and coordinator.livetrack.session_id
            ),
            "receiving": bool(
                coordinator.livetrack and coordinator.livetrack.receiving
            ),
        },
        "notify_targets": {
            "follower_entities": coordinator.notifier.targets.follower_entities,
            "legacy_services": coordinator.notifier.targets.legacy_services,
            "runner_entity": coordinator.notifier.targets.runner_entity,
            "notify_enabled": coordinator.notifier.enabled,
        },
        "history": {
            "total_runs": data.history.total_runs,
            "runs_this_week": data.history.runs_this_week,
            "distance_this_week_m": round(data.history.distance_this_week_m, 1),
            "distance_this_month_m": round(data.history.distance_this_month_m, 1),
            "pr_5k_s": data.history.pr_5k_s,
            "pr_10k_s": data.history.pr_10k_s,
            "longest_run_m": round(data.history.longest_run_m, 1),
        },
        "routes": [
            {
                "slug": route.slug,
                "name": route.name,
                "length_m": route.length_m,
                "point_count": route.point_count,
            }
            for route in coordinator.routes.values()
        ],
    }
