"""Tests for the config flow."""

from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.evaluator.const import DOMAIN

BASE = {
    "grid_import": "sensor.grid_import",
    "price_sensor": "sensor.price",
    "export_price_attribute": "credit",
    "battery_min_soc": 5,
    "movable_loads": [],
}


async def test_create_entry_without_battery(evaluator_hass: HomeAssistant) -> None:
    hass = evaluator_hass
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    with patch("custom_components.evaluator.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], BASE)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["grid_import"] == "sensor.grid_import"


async def test_incomplete_battery_is_rejected(evaluator_hass: HomeAssistant) -> None:
    hass = evaluator_hass
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**BASE, "battery_soc": "sensor.soc"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["battery_capacity"] == "battery_incomplete"


async def test_heating_needs_both_sensors(evaluator_hass: HomeAssistant) -> None:
    hass = evaluator_hass
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**BASE, "heating_forecast": "sensor.heating_forecast"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["heating_use"] == "heating_incomplete"
