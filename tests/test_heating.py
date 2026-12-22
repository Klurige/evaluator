"""Tests for the heating forecast accuracy."""

from datetime import date, timedelta
from unittest.mock import patch

import pytest

from homeassistant.core import HomeAssistant, State

from custom_components.evaluator.data import EvaluationError, day_bounds
from custom_components.evaluator.heating import (
    async_heating_day,
    heating_accuracy,
    month_heating_accuracy,
)

DAY = date(2026, 12, 8)
FORECAST = "sensor.heating_forecast"


def test_accuracy_is_smaller_over_larger() -> None:
    assert heating_accuracy(20.0, 20.0) == 100.0
    assert heating_accuracy(10.0, 20.0) == pytest.approx(50.0)
    assert heating_accuracy(40.0, 20.0) == pytest.approx(50.0)
    assert heating_accuracy(0.0, 0.0) == 100.0
    assert heating_accuracy(0.0, 5.0) == 0.0


def test_month_weights_days_by_their_heating() -> None:
    days = [
        {"forecast": 45.0, "actual": 50.0},  # cold day, 5 kWh off
        {"forecast": 2.0, "actual": 1.0},  # mild day, 50 % off
    ]
    # 1 - (5 + 1) / (50 + 2)
    assert month_heating_accuracy(days) == pytest.approx(100 * (1 - 6 / 52))
    assert month_heating_accuracy([]) is None


def forecast_history(before: bool = True, after: bool = True):
    start, _ = day_bounds(DAY)

    def history(hass, begin, end, entity_ids, **kwargs):
        states = []
        if before:
            for minutes, tomorrow in ((90, 18.0), (15, 21.0)):
                states.append(
                    State(
                        FORECAST,
                        "0.9",
                        {"energy_today_kwh": 30.0, "energy_tomorrow_kwh": tomorrow},
                        last_updated=start - timedelta(minutes=minutes),
                    )
                )
        if after:
            states.append(
                State(
                    FORECAST,
                    "0.9",
                    {"energy_today_kwh": 22.0, "energy_tomorrow_kwh": 25.0},
                    last_updated=start + timedelta(seconds=5),
                )
            )
        return {FORECAST: states}

    return history


def heating_statistics(kind: str, hours: int = 24):
    def statistics(hass, start, end, ids, period, units, types):
        assert period == "hour"
        rows = []
        for hour in range(hours):
            t = start.timestamp() + hour * 3600
            if kind == "energy":
                rows.append({"start": t, "change": 1.0, "mean": None})
            else:
                rows.append({"start": t, "change": None, "mean": 0.75})
        return {sid: rows for sid in ids}

    return statistics


async def run(hass, history, statistics, heating="sensor.heating_energy"):
    with (
        patch(
            "custom_components.evaluator.heating.history.get_significant_states",
            side_effect=history,
        ),
        patch(
            "custom_components.evaluator.heating.statistics_during_period",
            side_effect=statistics,
        ),
    ):
        return await async_heating_day(hass, FORECAST, heating, DAY)


async def test_forecast_from_just_before_midnight(
    evaluator_hass: HomeAssistant,
) -> None:
    result = await run(evaluator_hass, forecast_history(), heating_statistics("energy"))
    assert result["status"] == "ok"
    assert result["forecast_kwh"] == 21.0
    assert result["actual_kwh"] == 24.0
    assert result["error_kwh"] == -3.0
    assert result["accuracy"] == pytest.approx(87.5)


async def test_forecast_from_just_after_midnight(
    evaluator_hass: HomeAssistant,
) -> None:
    result = await run(
        evaluator_hass,
        forecast_history(before=False),
        heating_statistics("power"),
        heating="sensor.heating_power",
    )
    assert result["forecast_kwh"] == 22.0
    # A power sensor's hourly mean in kW is the hour's energy.
    assert result["actual_kwh"] == 18.0


async def test_no_forecast_recorded(evaluator_hass: HomeAssistant) -> None:
    with pytest.raises(EvaluationError):
        await run(
            evaluator_hass,
            forecast_history(before=False, after=False),
            heating_statistics("energy"),
        )


async def test_too_few_heating_statistics(evaluator_hass: HomeAssistant) -> None:
    with pytest.raises(EvaluationError):
        await run(evaluator_hass, forecast_history(), heating_statistics("energy", 20))
