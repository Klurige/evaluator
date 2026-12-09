"""The utilisation score sensor."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import Evaluator, EvaluatorConfigEntry
from .const import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EvaluatorConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the score sensor."""
    async_add_entities([EvaluatorScoreSensor(entry.runtime_data, entry.entry_id)])


class EvaluatorScoreSensor(SensorEntity):
    """How much of yesterday's possible savings was achieved."""

    _attr_has_entity_name = True
    _attr_translation_key = "score"
    _attr_should_poll = False
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0
    _attr_icon = "mdi:scale-balance"

    def __init__(self, evaluator: Evaluator, entry_id: str) -> None:
        """Initialize."""
        self._evaluator = evaluator
        self._attr_unique_id = f"{entry_id}_score"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name="Evaluator",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        """Follow new results."""
        self.async_on_remove(self._evaluator.async_add_listener(self._updated))

    @callback
    def _updated(self) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self) -> float | None:
        """The score, or unknown if the last evaluation failed."""
        result = self._evaluator.result
        if not result or result.get("status") != "ok":
            return None
        return result.get("score")

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The costs behind the score."""
        result = self._evaluator.result
        return dict(result) if result else None
