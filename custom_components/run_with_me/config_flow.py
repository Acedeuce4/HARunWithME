"""Config and options flows for RunWithMe."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.notify import DOMAIN as NOTIFY_DOMAIN
from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector
import voluptuous as vol

from .const import (
    CONF_AUTO_STOP_TIMEOUT,
    CONF_BATTERY_ENTITY,
    CONF_BATTERY_THRESHOLD,
    CONF_CADENCE_ENTITY,
    CONF_DEFAULT_MODE,
    CONF_DEFAULT_TARGET,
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
    DEFAULT_AUTO_STOP_TIMEOUT,
    DEFAULT_BATTERY_THRESHOLD,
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
    RunMode,
)
from .routes import RouteError

_LOGGER = logging.getLogger(__name__)

GPX_FILE_SELECTOR = selector.selector({"file": {"accept": ".gpx,application/gpx+xml"}})

TRACKER_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain=["device_tracker", "person"])
)
NOTIFY_MULTI_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="notify", multiple=True)
)
NOTIFY_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="notify")
)
SENSOR_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="sensor")
)
TEXT_MULTI_SELECTOR = selector.TextSelector(
    selector.TextSelectorConfig(multiple=True)
)
MODE_SELECTOR = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=[mode.value for mode in RunMode],
        translation_key="run_mode",
        mode=selector.SelectSelectorMode.DROPDOWN,
    )
)


def _number(
    minimum: float, maximum: float, step: float = 1, unit: str | None = None
) -> selector.NumberSelector:
    """Build a box-style number selector."""
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=minimum,
            max=maximum,
            step=step,
            unit_of_measurement=unit,
            mode=selector.NumberSelectorMode.BOX,
        )
    )


# Keys owned by each step. Writing every key of a step — including the ones the
# user left blank — is what makes clearing an optional entity possible.
FOLLOWER_KEYS = (
    CONF_FOLLOWER_ENTITIES,
    CONF_LEGACY_NOTIFY_SERVICES,
    CONF_LIVE_ACTIVITY,
    CONF_NOTIFY_RUNNER,
    CONF_RUNNER_NOTIFY_ENTITY,
)
SOURCE_KEYS = (
    CONF_HEART_RATE_ENTITY,
    CONF_CADENCE_ENTITY,
    CONF_BATTERY_ENTITY,
    CONF_HIGH_ACCURACY_SERVICE,
    CONF_ZONE_AUTO_START,
)
GARMIN_KEYS = (
    CONF_LIVETRACK_ENABLED,
    CONF_LIVETRACK_AUTO_START,
    CONF_GARMIN_ENABLED,
    CONF_GARMIN_SENSOR,
    CONF_GARMIN_PREFIX,
    CONF_WATCH_AUTO_START,
    CONF_TRUST_WATCH_DISTANCE,
)

STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_RUNNER_NAME): selector.TextSelector(),
        vol.Required(CONF_TRACKED_ENTITY): TRACKER_SELECTOR,
    }
)


def _mobile_app_services(hass: HomeAssistant) -> list[str]:
    """Every ``notify.mobile_app_*`` service on this instance, as bare names.

    These are the Companion app's per-device actions. They are the only targets
    that can carry a Live Activity, and their names are not guessable from the
    outside, so they are offered as a list rather than typed from memory.
    """
    services = hass.services.async_services().get(NOTIFY_DOMAIN, {})
    return sorted(name for name in services if name.startswith("mobile_app_"))


def _mobile_app_selector(
    hass: HomeAssistant, *, multiple: bool
) -> selector.SelectSelector:
    """Pick a Companion app service, or type one that is not running yet."""
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=_mobile_app_services(hass),
            multiple=multiple,
            custom_value=True,
            mode=selector.SelectSelectorMode.DROPDOWN,
        )
    )


def _followers_schema(hass: HomeAssistant, defaults: dict[str, Any]) -> vol.Schema:
    """Schema for choosing who receives updates."""
    return vol.Schema(
        {
            vol.Optional(
                CONF_FOLLOWER_ENTITIES, default=defaults.get(CONF_FOLLOWER_ENTITIES, [])
            ): NOTIFY_MULTI_SELECTOR,
            vol.Optional(
                CONF_LEGACY_NOTIFY_SERVICES,
                default=defaults.get(CONF_LEGACY_NOTIFY_SERVICES, []),
            ): _mobile_app_selector(hass, multiple=True),
            vol.Optional(
                CONF_NOTIFY_RUNNER, default=defaults.get(CONF_NOTIFY_RUNNER, True)
            ): selector.BooleanSelector(),
            vol.Optional(
                CONF_RUNNER_NOTIFY_ENTITY,
                description={
                    "suggested_value": defaults.get(CONF_RUNNER_NOTIFY_ENTITY)
                },
            ): NOTIFY_SELECTOR,
            vol.Optional(
                CONF_LIVE_ACTIVITY,
                default=defaults.get(CONF_LIVE_ACTIVITY, DEFAULT_LIVE_ACTIVITY),
            ): selector.BooleanSelector(),
        }
    )


def _sources_schema(hass: HomeAssistant, defaults: dict[str, Any]) -> vol.Schema:
    """Schema for the optional data sources."""
    return vol.Schema(
        {
            vol.Optional(
                CONF_HEART_RATE_ENTITY,
                description={"suggested_value": defaults.get(CONF_HEART_RATE_ENTITY)},
            ): SENSOR_SELECTOR,
            vol.Optional(
                CONF_CADENCE_ENTITY,
                description={"suggested_value": defaults.get(CONF_CADENCE_ENTITY)},
            ): SENSOR_SELECTOR,
            vol.Optional(
                CONF_BATTERY_ENTITY,
                description={"suggested_value": defaults.get(CONF_BATTERY_ENTITY)},
            ): SENSOR_SELECTOR,
            vol.Optional(
                CONF_HIGH_ACCURACY_SERVICE,
                description={
                    "suggested_value": defaults.get(CONF_HIGH_ACCURACY_SERVICE)
                },
            ): _mobile_app_selector(hass, multiple=False),
            vol.Optional(
                CONF_ZONE_AUTO_START,
                default=defaults.get(CONF_ZONE_AUTO_START, False),
            ): selector.BooleanSelector(),
        }
    )


def _garmin_schema(defaults: dict[str, Any]) -> vol.Schema:
    """Schema for the optional Garmin LiveTrack source."""
    return vol.Schema(
        {
            vol.Optional(
                CONF_LIVETRACK_ENABLED,
                default=defaults.get(CONF_LIVETRACK_ENABLED, False),
            ): selector.BooleanSelector(),
            vol.Optional(
                CONF_LIVETRACK_AUTO_START,
                default=defaults.get(CONF_LIVETRACK_AUTO_START, True),
            ): selector.BooleanSelector(),
            vol.Optional(
                CONF_GARMIN_ENABLED, default=defaults.get(CONF_GARMIN_ENABLED, False)
            ): selector.BooleanSelector(),
            vol.Optional(
                CONF_GARMIN_SENSOR,
                description={"suggested_value": defaults.get(CONF_GARMIN_SENSOR)},
            ): SENSOR_SELECTOR,
            vol.Optional(
                CONF_GARMIN_PREFIX,
                description={"suggested_value": defaults.get(CONF_GARMIN_PREFIX)},
            ): selector.TextSelector(),
            vol.Optional(
                CONF_WATCH_AUTO_START,
                default=defaults.get(CONF_WATCH_AUTO_START, True),
            ): selector.BooleanSelector(),
            vol.Optional(
                CONF_TRUST_WATCH_DISTANCE,
                default=defaults.get(CONF_TRUST_WATCH_DISTANCE, True),
            ): selector.BooleanSelector(),
        }
    )


def _tuning_schema(defaults: dict[str, Any]) -> vol.Schema:
    """Schema for run defaults, safety and GPS filtering."""
    return vol.Schema(
        {
            vol.Optional(
                CONF_DEFAULT_MODE,
                default=defaults.get(CONF_DEFAULT_MODE, RunMode.FREE.value),
            ): MODE_SELECTOR,
            vol.Optional(
                CONF_DEFAULT_TARGET,
                default=defaults.get(CONF_DEFAULT_TARGET, DEFAULT_TARGET_DISTANCE),
            ): _number(0.5, 300, 0.1, "km"),
            vol.Optional(
                CONF_WAYPOINT_INTERVAL,
                default=defaults.get(CONF_WAYPOINT_INTERVAL, DEFAULT_WAYPOINT_INTERVAL),
            ): _number(0, 20000, 100, "m"),
            vol.Optional(
                CONF_STALL_TIMEOUT,
                default=defaults.get(CONF_STALL_TIMEOUT, DEFAULT_STALL_TIMEOUT),
            ): _number(60, 3600, 30, "s"),
            vol.Optional(
                CONF_STALL_DISTANCE,
                default=defaults.get(CONF_STALL_DISTANCE, DEFAULT_STALL_DISTANCE),
            ): _number(5, 200, 5, "m"),
            vol.Optional(
                CONF_AUTO_STOP_TIMEOUT,
                default=defaults.get(CONF_AUTO_STOP_TIMEOUT, DEFAULT_AUTO_STOP_TIMEOUT),
            ): _number(120, 7200, 60, "s"),
            vol.Optional(
                CONF_BATTERY_THRESHOLD,
                default=defaults.get(CONF_BATTERY_THRESHOLD, DEFAULT_BATTERY_THRESHOLD),
            ): _number(0, 100, 1, "%"),
            vol.Optional(
                CONF_WEIGHT_KG,
                default=defaults.get(CONF_WEIGHT_KG, DEFAULT_WEIGHT_KG),
            ): _number(20, 250, 0.5, "kg"),
            vol.Optional(
                CONF_MAX_GPS_ACCURACY,
                default=defaults.get(CONF_MAX_GPS_ACCURACY, DEFAULT_MAX_GPS_ACCURACY),
            ): _number(5, 500, 5, "m"),
            vol.Optional(
                CONF_MIN_MOVE_DISTANCE,
                default=defaults.get(CONF_MIN_MOVE_DISTANCE, DEFAULT_MIN_MOVE_DISTANCE),
            ): _number(0, 50, 1, "m"),
            vol.Optional(
                CONF_MAX_SPEED,
                default=defaults.get(CONF_MAX_SPEED, DEFAULT_MAX_SPEED),
            ): _number(2, 50, 0.5, "m/s"),
            vol.Optional(
                CONF_MOVING_SPEED_THRESHOLD,
                default=defaults.get(
                    CONF_MOVING_SPEED_THRESHOLD, DEFAULT_MOVING_SPEED_THRESHOLD
                ),
            ): _number(0, 5, 0.1, "m/s"),
            vol.Optional(
                CONF_PACE_WINDOW,
                default=defaults.get(CONF_PACE_WINDOW, DEFAULT_PACE_WINDOW),
            ): _number(100, 5000, 50, "m"),
            vol.Optional(
                CONF_SPLIT_DISTANCE,
                default=defaults.get(CONF_SPLIT_DISTANCE, DEFAULT_SPLIT_DISTANCE),
            ): _number(100, 10000, 100, "m"),
        }
    )


class RunWithMeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the initial setup: one config entry per tracked runner."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialise an empty flow."""
        self._data: dict[str, Any] = {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Name the runner and pick the entity to track."""
        if user_input is not None:
            await self.async_set_unique_id(user_input[CONF_TRACKED_ENTITY])
            self._abort_if_unique_id_configured()
            self._data.update(user_input)
            return await self.async_step_followers()
        return self.async_show_form(step_id="user", data_schema=STEP_USER_SCHEMA)

    async def async_step_followers(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick who receives run updates."""
        if user_input is not None:
            self._data.update(user_input)
            return await self.async_step_sources()
        return self.async_show_form(
            step_id="followers", data_schema=_followers_schema(self.hass, {})
        )

    async def async_step_sources(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the optional heart-rate, cadence and battery sensors."""
        if user_input is not None:
            self._data.update(user_input)
            return await self.async_step_garmin()
        return self.async_show_form(
            step_id="sources", data_schema=_sources_schema(self.hass, {})
        )

    async def async_step_garmin(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Optionally wire in the Garmin LiveTrack source."""
        if user_input is not None:
            self._data.update(user_input)
            name = self._data[CONF_RUNNER_NAME]
            options = {
                key: value
                for key, value in self._data.items()
                if key not in (CONF_RUNNER_NAME, CONF_TRACKED_ENTITY)
            }
            return self.async_create_entry(
                title=f"{name} (RunWithMe)",
                data={
                    CONF_RUNNER_NAME: name,
                    CONF_TRACKED_ENTITY: self._data[CONF_TRACKED_ENTITY],
                },
                options=options,
            )
        return self.async_show_form(step_id="garmin", data_schema=_garmin_schema({}))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: Any) -> RunWithMeOptionsFlow:
        """Return the options flow."""
        return RunWithMeOptionsFlow()


class RunWithMeOptionsFlow(OptionsFlow):
    """Change settings, notification targets, sources and routes."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the options menu."""
        return self.async_show_menu(
            step_id="init",
            menu_options=["tuning", "followers", "sources", "garmin", "routes"],
        )

    def _merged(self) -> dict[str, Any]:
        """Current options, falling back to entry data."""
        return {**self.config_entry.data, **self.config_entry.options}

    def _save(self, updates: dict[str, Any]) -> ConfigFlowResult:
        """Persist an options update."""
        return self.async_create_entry(
            data={**self.config_entry.options, **updates}
        )

    def _save_step(
        self, user_input: dict[str, Any], keys: tuple[str, ...]
    ) -> ConfigFlowResult:
        """Persist every key a step owns, so blanks clear stored values."""
        return self._save({key: user_input.get(key) for key in keys})

    async def async_step_tuning(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Run defaults, safety thresholds and GPS filtering."""
        if user_input is not None:
            return self._save(user_input)
        return self.async_show_form(
            step_id="tuning", data_schema=_tuning_schema(self._merged())
        )

    async def async_step_followers(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change who receives updates."""
        if user_input is not None:
            return self._save_step(user_input, FOLLOWER_KEYS)
        return self.async_show_form(
            step_id="followers", data_schema=_followers_schema(self.hass, self._merged())
        )

    async def async_step_sources(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the vitals sensors and auto-start behaviour."""
        if user_input is not None:
            return self._save_step(user_input, SOURCE_KEYS)
        return self.async_show_form(
            step_id="sources", data_schema=_sources_schema(self.hass, self._merged())
        )

    async def async_step_garmin(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the Garmin LiveTrack source."""
        if user_input is not None:
            return self._save_step(user_input, GARMIN_KEYS)
        return self.async_show_form(
            step_id="garmin", data_schema=_garmin_schema(self._merged())
        )

    async def async_step_routes(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose to add or remove GPX routes."""
        return self.async_show_menu(
            step_id="routes", menu_options=["add_route", "remove_route"]
        )

    async def async_step_add_route(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Upload a GPX file and register it as a route."""
        errors: dict[str, str] = {}
        if user_input is not None:
            coordinator = self.config_entry.runtime_data
            try:
                route = await coordinator.async_import_uploaded_route(
                    user_input["file"],
                    name=user_input.get("name") or None,
                    register=False,
                )
            except RouteError as err:
                _LOGGER.warning("Route import rejected: %s", err)
                errors["base"] = "invalid_gpx"
            except (OSError, ValueError) as err:
                _LOGGER.error("Route import failed: %s", err)
                errors["base"] = "import_failed"
            else:
                return self._save({CONF_ROUTES: coordinator.route_options_with(route)})

        return self.async_show_form(
            step_id="add_route",
            data_schema=vol.Schema(
                {
                    vol.Required("file"): GPX_FILE_SELECTOR,
                    vol.Optional("name"): selector.TextSelector(),
                }
            ),
            errors=errors,
        )

    async def async_step_remove_route(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Delete one or more stored routes."""
        coordinator = self.config_entry.runtime_data
        routes = coordinator.routes
        if not routes:
            return self.async_abort(reason="no_routes")

        if user_input is not None:
            slugs = set(user_input["routes"])
            for slug in slugs:
                await coordinator.async_delete_route_file_only(slug)
            return self._save({CONF_ROUTES: coordinator.route_options_without(slugs)})

        return self.async_show_form(
            step_id="remove_route",
            data_schema=vol.Schema(
                {
                    vol.Required("routes"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(
                                    value=route.slug,
                                    label=(
                                        f"{route.name}"
                                        f" ({route.length_m / 1000:.1f} km)"
                                    ),
                                )
                                for route in routes.values()
                            ],
                            multiple=True,
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
        )
