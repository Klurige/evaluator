"""The utilisation score sensor."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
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
    """Set up the sensors."""
    currency = hass.config.currency
    evaluator = entry.runtime_data
    entities: list[SensorEntity] = [
        EvaluatorScoreSensor(evaluator, entry.entry_id),
        EvaluatorMonthScoreSensor(evaluator, entry.entry_id),
        EvaluatorSavingsSensor(evaluator, entry.entry_id, currency),
        EvaluatorMissedSavingsSensor(evaluator, entry.entry_id, currency),
    ]
    if evaluator.heating_configured:
        entities += [
            EvaluatorHeatingForecastSensor(evaluator, entry.entry_id),
            EvaluatorHeatingForecastMonthSensor(evaluator, entry.entry_id),
        ]
    async_add_entities(entities)


class EvaluatorSensor(SensorEntity):
    """Shows one value from the latest result."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _result_key: str

    def __init__(self, evaluator: Evaluator, entry_id: str) -> None:
        """Initialize."""
        self._evaluator = evaluator
        self._attr_unique_id = f"{entry_id}_{self._result_key}"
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
        """The value, or unknown if the last evaluation failed."""
        result = self._evaluator.result
        if not result or result.get("status") != "ok":
            return None
        return result.get(self._result_key)


class EvaluatorScoreSensor(EvaluatorSensor):
    """How much of yesterday's possible savings was achieved."""

    _result_key = "score"
    _attr_translation_key = "score"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0
    _attr_icon = "mdi:scale-balance"

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The costs behind the score."""
        result = self._evaluator.result
        return dict(result) if result else None


class EvaluatorMonthScoreSensor(EvaluatorSensor):
    """Share of this month's possible savings that was achieved.

    Days count by how much they had to win, so a day with little at stake
    hardly moves it.
    """

    _result_key = "month_score"
    _attr_translation_key = "month_score"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0
    _attr_icon = "mdi:calendar-month"

    @property
    def native_value(self) -> float | None:
        """The month's score so far."""
        summary = self._evaluator.month_summary()
        return summary.get("score") if summary else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The month's totals."""
        summary = self._evaluator.month_summary()
        if not summary:
            return None
        return {k: v for k, v in summary.items() if k != "score"}


class EvaluatorMoneySensor(EvaluatorSensor):
    """An amount of money from yesterday's result."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_suggested_display_precision = 2

    def __init__(self, evaluator: Evaluator, entry_id: str, currency: str) -> None:
        """Initialize."""
        super().__init__(evaluator, entry_id)
        self._attr_native_unit_of_measurement = currency

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Which day the value is for."""
        result = self._evaluator.result
        return {"date": result.get("date")} if result else None


class EvaluatorSavingsSensor(EvaluatorMoneySensor):
    """How much yesterday saved compared with no battery and no control.

    Negative when the day cost more than doing nothing would have.
    """

    _result_key = "achieved_savings"
    _attr_translation_key = "savings"


class EvaluatorMissedSavingsSensor(EvaluatorMoneySensor):
    """How much more yesterday could have saved."""

    _result_key = "missed_savings"
    _attr_translation_key = "missed_savings"


class EvaluatorHeatingForecastSensor(EvaluatorSensor):
    """How well yesterday's heating forecast matched the heating used.

    The smaller of forecast and actual energy over the larger.
    """

    _result_key = "heating_forecast_accuracy"
    _attr_translation_key = "heating_forecast_accuracy"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0
    _attr_icon = "mdi:home-thermometer"

    def _heating(self) -> dict[str, Any] | None:
        result = self._evaluator.result
        return result.get("heating") if result else None

    @property
    def native_value(self) -> float | None:
        """The accuracy, or unknown if the day could not be scored."""
        heating = self._heating()
        if not heating or heating.get("status") != "ok":
            return None
        return heating.get("accuracy")

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The forecast and actual energy behind it."""
        heating = self._heating()
        if heating is None:
            return None
        attributes = {k: v for k, v in heating.items() if k != "accuracy"}
        return {"date": self._evaluator.result["date"], **attributes}


class EvaluatorHeatingForecastMonthSensor(EvaluatorSensor):
    """How well this month's heating forecasts matched the heating used.

    Days count by their heating energy, so mild days hardly move it.
    """

    _result_key = "heating_forecast_month_accuracy"
    _attr_translation_key = "heating_forecast_month_accuracy"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0
    _attr_icon = "mdi:calendar-month"

    @property
    def native_value(self) -> float | None:
        """The month's accuracy so far."""
        summary = self._evaluator.heating_month_summary()
        return summary.get("accuracy") if summary else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The month's totals."""
        summary = self._evaluator.heating_month_summary()
        if not summary:
            return None
        return {k: v for k, v in summary.items() if k != "accuracy"}
