"""Config flow for the Evaluator integration."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector

from .const import (
    CONF_BATTERY_CAPACITY,
    CONF_BATTERY_CHARGE,
    CONF_BATTERY_DISCHARGE,
    CONF_BATTERY_MAX_CHARGE,
    CONF_BATTERY_MAX_DISCHARGE,
    CONF_BATTERY_MIN_SOC,
    CONF_BATTERY_SOC,
    CONF_BATTERY_WEAR_COST,
    CONF_EXPORT_PRICE_ATTRIBUTE,
    CONF_GRID_EXPORT,
    CONF_GRID_IMPORT,
    CONF_HEATING_FORECAST,
    CONF_HEATING_USE,
    CONF_HOUSE_CONSUMPTION,
    CONF_MOVABLE_LOADS,
    CONF_PRICE_SENSOR,
    CONF_SOLAR_PRODUCTION,
    DEFAULT_BATTERY_MIN_SOC,
    DEFAULT_EXPORT_PRICE_ATTRIBUTE,
    DEFAULT_NAME,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

ENERGY_SENSOR = selector.EntitySelector(
    selector.EntitySelectorConfig(
        domain="sensor", device_class=SensorDeviceClass.ENERGY
    )
)
BATTERY_SENSOR = selector.EntitySelector(
    selector.EntitySelectorConfig(
        domain="sensor", device_class=SensorDeviceClass.BATTERY
    )
)
ANY_SENSOR = selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor"))
HEATING_SENSOR = selector.EntitySelector(
    selector.EntitySelectorConfig(
        domain="sensor",
        device_class=[SensorDeviceClass.ENERGY, SensorDeviceClass.POWER],
    )
)
MOVABLE_SENSORS = selector.EntitySelector(
    selector.EntitySelectorConfig(
        domain="sensor", device_class=SensorDeviceClass.ENERGY, multiple=True
    )
)


def _number(unit: str, maximum: float, step: float = 0.1) -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=0,
            max=maximum,
            step=step,
            unit_of_measurement=unit,
            mode=selector.NumberSelectorMode.BOX,
        )
    )


def _optional(key: str, defaults: Mapping[str, Any]) -> vol.Optional:
    if defaults.get(key) not in (None, ""):
        return vol.Optional(key, description={"suggested_value": defaults[key]})
    return vol.Optional(key)


def build_schema(defaults: Mapping[str, Any], currency: str) -> vol.Schema:
    """Settings form, pre-filled from defaults."""
    return vol.Schema(
        {
            vol.Required(
                CONF_GRID_IMPORT, default=defaults.get(CONF_GRID_IMPORT, vol.UNDEFINED)
            ): ENERGY_SENSOR,
            _optional(CONF_GRID_EXPORT, defaults): ENERGY_SENSOR,
            vol.Required(
                CONF_PRICE_SENSOR,
                default=defaults.get(CONF_PRICE_SENSOR, vol.UNDEFINED),
            ): ANY_SENSOR,
            vol.Optional(
                CONF_EXPORT_PRICE_ATTRIBUTE,
                default=defaults.get(
                    CONF_EXPORT_PRICE_ATTRIBUTE, DEFAULT_EXPORT_PRICE_ATTRIBUTE
                ),
            ): selector.TextSelector(),
            _optional(CONF_HOUSE_CONSUMPTION, defaults): ENERGY_SENSOR,
            _optional(CONF_SOLAR_PRODUCTION, defaults): ENERGY_SENSOR,
            _optional(CONF_BATTERY_CHARGE, defaults): ENERGY_SENSOR,
            _optional(CONF_BATTERY_DISCHARGE, defaults): ENERGY_SENSOR,
            _optional(CONF_BATTERY_SOC, defaults): BATTERY_SENSOR,
            _optional(CONF_BATTERY_CAPACITY, defaults): _number("kWh", 1000),
            vol.Optional(
                CONF_BATTERY_MIN_SOC,
                default=defaults.get(CONF_BATTERY_MIN_SOC, DEFAULT_BATTERY_MIN_SOC),
            ): _number("%", 100, 1),
            _optional(CONF_BATTERY_MAX_CHARGE, defaults): _number("kW", 1000),
            _optional(CONF_BATTERY_MAX_DISCHARGE, defaults): _number("kW", 1000),
            vol.Optional(
                CONF_BATTERY_WEAR_COST,
                default=defaults.get(CONF_BATTERY_WEAR_COST, 0.0),
            ): _number(f"{currency}/kWh", 100, 0.01),
            vol.Optional(
                CONF_MOVABLE_LOADS, default=list(defaults.get(CONF_MOVABLE_LOADS, []))
            ): MOVABLE_SENSORS,
            _optional(CONF_HEATING_FORECAST, defaults): ANY_SENSOR,
            _optional(CONF_HEATING_USE, defaults): HEATING_SENSOR,
        }
    )


def validate(user_input: Mapping[str, Any]) -> dict[str, str]:
    """Return form errors."""
    errors: dict[str, str] = {}
    battery_keys = (CONF_BATTERY_CHARGE, CONF_BATTERY_DISCHARGE, CONF_BATTERY_SOC)
    if any(user_input.get(k) for k in battery_keys):
        for key in (*battery_keys, CONF_BATTERY_CAPACITY):
            if not user_input.get(key):
                errors[key] = "battery_incomplete"
        for key in (CONF_BATTERY_MAX_CHARGE, CONF_BATTERY_MAX_DISCHARGE):
            if not user_input.get(key):
                errors[key] = "battery_incomplete"
    if bool(user_input.get(CONF_HEATING_FORECAST)) != bool(
        user_input.get(CONF_HEATING_USE)
    ):
        for key in (CONF_HEATING_FORECAST, CONF_HEATING_USE):
            if not user_input.get(key):
                errors[key] = "heating_incomplete"
    return errors


async def energy_dashboard_defaults(hass: HomeAssistant) -> dict[str, Any]:
    """Suggest sensors from the Energy dashboard's settings."""
    defaults: dict[str, Any] = {}
    try:
        from homeassistant.components.energy.data import (  # noqa: PLC0415
            async_get_manager,
        )

        manager = await async_get_manager(hass)
        sources = (manager.data or {}).get("energy_sources", [])
    except Exception:  # noqa: BLE001
        _LOGGER.debug("No Energy dashboard settings to use as defaults")
        return defaults
    for source in sources:
        kind = source.get("type")
        if kind == "grid":
            imp = source.get("stat_energy_from") or next(
                (f.get("stat_energy_from") for f in source.get("flow_from", [])),
                None,
            )
            exp = source.get("stat_energy_to") or next(
                (f.get("stat_energy_to") for f in source.get("flow_to", [])), None
            )
            price = source.get("entity_energy_price") or next(
                (f.get("entity_energy_price") for f in source.get("flow_from", [])),
                None,
            )
            for key, value in (
                (CONF_GRID_IMPORT, imp),
                (CONF_GRID_EXPORT, exp),
                (CONF_PRICE_SENSOR, price),
            ):
                if value and key not in defaults:
                    defaults[key] = value
        elif kind == "solar":
            defaults.setdefault(CONF_SOLAR_PRODUCTION, source.get("stat_energy_from"))
        elif kind == "battery":
            defaults.setdefault(CONF_BATTERY_CHARGE, source.get("stat_energy_to"))
            defaults.setdefault(CONF_BATTERY_DISCHARGE, source.get("stat_energy_from"))
    return {k: v for k, v in defaults.items() if v}


class EvaluatorConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Evaluator."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Create the options flow."""
        return EvaluatorOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = validate(user_input)
            if not errors:
                return self.async_create_entry(title=DEFAULT_NAME, data=user_input)
        defaults = user_input or await energy_dashboard_defaults(self.hass)
        return self.async_show_form(
            step_id="user",
            data_schema=build_schema(defaults, self.hass.config.currency),
            errors=errors,
        )


class EvaluatorOptionsFlow(OptionsFlow):
    """Change the settings."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the settings form."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = validate(user_input)
            if not errors:
                return self.async_create_entry(data=user_input)
        defaults = user_input or dict(
            self.config_entry.options or self.config_entry.data
        )
        return self.async_show_form(
            step_id="init",
            data_schema=build_schema(defaults, self.hass.config.currency),
            errors=errors,
        )
