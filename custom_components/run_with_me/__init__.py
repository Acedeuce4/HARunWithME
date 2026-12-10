"""The RunWithMe integration."""

from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er
import voluptuous as vol

from .const import (
    ATTR_FILE,
    ATTR_INJECT_HR,
    ATTR_MODE,
    ATTR_NAME,
    ATTR_NOTIFY,
    ATTR_ROUTE,
    ATTR_RUN_ID,
    ATTR_SPEED_MULTIPLIER,
    ATTR_TARGET_DISTANCE,
    DATA_DIR,
    DOMAIN,
    PLATFORMS,
    SERVICE_DELETE_RUN,
    SERVICE_GENERATE_DASHBOARD,
    SERVICE_IMPORT_ROUTE,
    SERVICE_LAP,
    SERVICE_PAUSE_RUN,
    SERVICE_REPLAY_GPX,
    SERVICE_RESUME_RUN,
    SERVICE_START_RUN,
    SERVICE_STOP_RUN,
    RunMode,
)
from .coordinator import RunCoordinator
from .dashboard import async_generate_dashboard
from .routes import RouteError

_LOGGER = logging.getLogger(__name__)

type RunWithMeConfigEntry = ConfigEntry[RunCoordinator]

CONF_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_PATH = "path"

TARGET_SCHEMA = {
    vol.Optional(CONF_CONFIG_ENTRY_ID): cv.string,
    vol.Optional(ATTR_ENTITY_ID): cv.entity_ids,
}

START_RUN_SCHEMA = vol.Schema(
    {
        **TARGET_SCHEMA,
        vol.Optional(ATTR_MODE): vol.In([mode.value for mode in RunMode]),
        vol.Optional(ATTR_ROUTE): cv.string,
        vol.Optional(ATTR_TARGET_DISTANCE): vol.All(
            vol.Coerce(float), vol.Range(min=0.1, max=500)
        ),
        vol.Optional(ATTR_NOTIFY): cv.boolean,
    }
)

SIMPLE_SCHEMA = vol.Schema(TARGET_SCHEMA)

IMPORT_ROUTE_SCHEMA = vol.Schema(
    {
        **TARGET_SCHEMA,
        vol.Optional(ATTR_FILE): cv.string,
        vol.Optional(ATTR_PATH): cv.string,
        vol.Optional(ATTR_NAME): cv.string,
    }
)

DELETE_RUN_SCHEMA = vol.Schema({**TARGET_SCHEMA, vol.Required(ATTR_RUN_ID): cv.string})

GENERATE_DASHBOARD_SCHEMA = vol.Schema(
    {
        **TARGET_SCHEMA,
        vol.Optional(ATTR_PATH): cv.string,
    }
)

REPLAY_SCHEMA = vol.Schema(
    {
        **TARGET_SCHEMA,
        vol.Required(ATTR_PATH): cv.string,
        vol.Optional(ATTR_SPEED_MULTIPLIER, default=10.0): vol.All(
            vol.Coerce(float), vol.Range(min=1, max=200)
        ),
        vol.Optional(ATTR_INJECT_HR, default=True): cv.boolean,
    }
)


async def async_setup_entry(hass: HomeAssistant, entry: RunWithMeConfigEntry) -> bool:
    """Set up RunWithMe from a config entry."""
    coordinator = RunCoordinator(hass, entry)
    await coordinator.async_initialize()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    _async_register_services(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: RunWithMeConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_shutdown()
    return unloaded


async def _async_options_updated(
    hass: HomeAssistant, entry: RunWithMeConfigEntry
) -> None:
    """Apply changed options in place, so a run is never interrupted."""
    coordinator: RunCoordinator = entry.runtime_data
    await coordinator.async_options_updated()


def _resolve_coordinators(hass: HomeAssistant, call: ServiceCall) -> list[RunCoordinator]:
    """Find which runners a service call applies to."""
    entries: list[RunWithMeConfigEntry] = [
        entry
        for entry in hass.config_entries.async_loaded_entries(DOMAIN)
        if hasattr(entry, "runtime_data")
    ]
    if not entries:
        raise ServiceValidationError("RunWithMe is not set up")

    entry_id = call.data.get(CONF_CONFIG_ENTRY_ID)
    if entry_id:
        matched = [entry for entry in entries if entry.entry_id == entry_id]
        if not matched:
            raise ServiceValidationError(f"Unknown RunWithMe entry: {entry_id}")
        return [entry.runtime_data for entry in matched]

    entity_ids = call.data.get(ATTR_ENTITY_ID) or []
    if entity_ids:
        registry = er.async_get(hass)
        wanted: set[str] = set()
        for entity_id in entity_ids:
            registry_entry = registry.async_get(entity_id)
            if registry_entry and registry_entry.config_entry_id:
                wanted.add(registry_entry.config_entry_id)
        matched = [entry for entry in entries if entry.entry_id in wanted]
        if not matched:
            raise ServiceValidationError(
                f"No RunWithMe runner matches {', '.join(entity_ids)}"
            )
        return [entry.runtime_data for entry in matched]

    if len(entries) > 1:
        raise ServiceValidationError(
            "Several runners are configured; pass config_entry_id or entity_id"
        )
    return [entries[0].runtime_data]


def _async_register_services(hass: HomeAssistant) -> None:
    """Register the domain services once."""
    if hass.services.has_service(DOMAIN, SERVICE_START_RUN):
        return

    async def async_start_run(call: ServiceCall) -> None:
        for coordinator in _resolve_coordinators(hass, call):
            await coordinator.async_start_run(
                mode=call.data.get(ATTR_MODE),
                route=call.data.get(ATTR_ROUTE),
                target_distance_km=call.data.get(ATTR_TARGET_DISTANCE),
                notify=call.data.get(ATTR_NOTIFY),
                trigger="service",
            )

    async def async_stop_run(call: ServiceCall) -> None:
        for coordinator in _resolve_coordinators(hass, call):
            await coordinator.async_stop_run(reason="service")

    async def async_pause_run(call: ServiceCall) -> None:
        for coordinator in _resolve_coordinators(hass, call):
            await coordinator.async_pause_run()

    async def async_resume_run(call: ServiceCall) -> None:
        for coordinator in _resolve_coordinators(hass, call):
            await coordinator.async_resume_run()

    async def async_lap(call: ServiceCall) -> None:
        for coordinator in _resolve_coordinators(hass, call):
            await coordinator.async_lap()

    async def async_import_route(call: ServiceCall) -> ServiceResponse:
        file_id = call.data.get(ATTR_FILE)
        raw_path = call.data.get(ATTR_PATH)
        if not file_id and not raw_path:
            raise ServiceValidationError("Provide either file or path")

        imported: list[dict[str, object]] = []
        for coordinator in _resolve_coordinators(hass, call):
            try:
                if file_id:
                    route = await coordinator.async_import_uploaded_route(
                        file_id, name=call.data.get(ATTR_NAME)
                    )
                else:
                    path = await hass.async_add_executor_job(
                        _validate_local_path, hass, str(raw_path)
                    )
                    route = await coordinator.async_import_route(
                        path, name=call.data.get(ATTR_NAME)
                    )
            except RouteError as err:
                raise ServiceValidationError(str(err)) from err
            except (OSError, ValueError) as err:
                raise HomeAssistantError(f"Could not import route: {err}") from err
            imported.append(route.to_dict())
        return {"routes": imported}

    async def async_delete_run(call: ServiceCall) -> None:
        run_id = call.data[ATTR_RUN_ID]
        for coordinator in _resolve_coordinators(hass, call):
            await coordinator.history.async_delete(run_id)

    async def async_replay_gpx(call: ServiceCall) -> None:
        path = await hass.async_add_executor_job(
            _validate_local_path, hass, call.data[ATTR_PATH]
        )
        for coordinator in _resolve_coordinators(hass, call):
            await coordinator.async_replay_gpx(
                path,
                speed_multiplier=call.data[ATTR_SPEED_MULTIPLIER],
                inject_heart_rate=call.data[ATTR_INJECT_HR],
            )

    async def async_generate_dashboard_service(call: ServiceCall) -> ServiceResponse:
        raw_path = call.data.get(ATTR_PATH)
        dashboards: list[dict[str, object]] = []
        for coordinator in _resolve_coordinators(hass, call):
            path = None
            if raw_path:
                path = await hass.async_add_executor_job(
                    _validate_output_path, hass, str(raw_path)
                )
            try:
                dashboards.append(
                    await async_generate_dashboard(
                        hass,
                        coordinator.entry,
                        coordinator.runner_name,
                        path=path,
                    )
                )
            except OSError as err:
                raise HomeAssistantError(
                    f"Could not generate the dashboard: {err}"
                ) from err
        return {"dashboards": dashboards}

    hass.services.async_register(DOMAIN, SERVICE_START_RUN, async_start_run, START_RUN_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_STOP_RUN, async_stop_run, SIMPLE_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_PAUSE_RUN, async_pause_run, SIMPLE_SCHEMA)
    hass.services.async_register(
        DOMAIN, SERVICE_RESUME_RUN, async_resume_run, SIMPLE_SCHEMA
    )
    hass.services.async_register(DOMAIN, SERVICE_LAP, async_lap, SIMPLE_SCHEMA)
    hass.services.async_register(
        DOMAIN,
        SERVICE_IMPORT_ROUTE,
        async_import_route,
        IMPORT_ROUTE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_DELETE_RUN, async_delete_run, DELETE_RUN_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, SERVICE_REPLAY_GPX, async_replay_gpx, REPLAY_SCHEMA
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_GENERATE_DASHBOARD,
        async_generate_dashboard_service,
        GENERATE_DASHBOARD_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )


def _resolve_user_path(hass: HomeAssistant, raw_path: str) -> Path:
    """Resolve a user-supplied path, refusing anything out of bounds.

    Two locations are accepted. A relative path is taken as relative to
    ``config/run_with_me/`` — the directory this integration already owns — so
    the everyday cases need no configuration at all: drop a GPX next to the
    imported routes and replay it by name, or write a dashboard beside them.
    An absolute path is accepted only inside that directory or inside
    ``allowlist_external_dirs``, which is what guards ``/media`` and friends.

    Blocking: resolving and stat-ing a path both touch the filesystem.
    """
    data_dir = Path(hass.config.path(DATA_DIR)).resolve()
    candidate = Path(raw_path).expanduser()
    if not candidate.is_absolute():
        candidate = data_dir / candidate
    # Resolve before comparing, so neither ".." nor a symlink can walk out of
    # the directory the check is meant to confine the path to.
    resolved = candidate.resolve()

    if resolved.is_relative_to(data_dir) or hass.config.is_allowed_path(str(resolved)):
        return resolved

    raise ServiceValidationError(
        f"{resolved} is out of bounds. Use a path under {data_dir}"
        " (a relative path is taken as relative to it), or add the directory to"
        " allowlist_external_dirs in configuration.yaml"
    )


def _validate_local_path(hass: HomeAssistant, raw_path: str) -> Path:
    """Resolve a user-supplied path to read from. Blocking."""
    path = _resolve_user_path(hass, raw_path)
    if not path.is_file():
        raise ServiceValidationError(f"No such file: {path}")
    return path


def _validate_output_path(hass: HomeAssistant, raw_path: str) -> Path:
    """Resolve a path to write to. Blocking.

    The file need not exist yet; ``is_allowed_path`` falls back to checking the
    parent directory for exactly this case.
    """
    return _resolve_user_path(hass, raw_path)
