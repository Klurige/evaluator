"""How well did the heating forecast for a day match the heating used?

The forecast is the one that held as the day began: the daily energy that a
heating forecast sensor gave for the coming day just before midnight. It is
compared with the energy the heating actually used that day.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta
from functools import partial
from typing import Any

from homeassistant.components.recorder import get_instance, history
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.const import (
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfEnergy,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant, State

from .const import (
    HEATING_ENERGY_TODAY,
    HEATING_ENERGY_TOMORROW,
    HEATING_FORECAST_AFTER,
    HEATING_FORECAST_BEFORE,
)
from .data import MIN_COVERAGE, EvaluationError, day_bounds

# Below this, in kWh, a day had no heating to forecast.
HEATING_TOLERANCE = 0.05


def heating_accuracy(forecast: float, actual: float) -> float:
    """Smaller of forecast and actual over the larger, in percent.

    100 is a perfect forecast; a forecast twice or half the actual is 50.
    """
    larger = max(forecast, actual)
    if larger <= HEATING_TOLERANCE:
        return 100.0
    return max(0.0, min(forecast, actual)) / larger * 100


def month_heating_accuracy(days: list[Mapping[str, float]]) -> float | None:
    """Accuracy over several days, each weighted by its larger energy.

    The days' misses are added up, so a mild day with little heating hardly
    moves it.
    """
    if not days:
        return None
    weight = sum(max(d["forecast"], d["actual"]) for d in days)
    if weight <= HEATING_TOLERANCE:
        return 100.0
    missed = sum(abs(d["forecast"] - d["actual"]) for d in days)
    return max(0.0, 100 * (1 - missed / weight))


async def async_heating_day(
    hass: HomeAssistant, forecast_entity: str, heating_entity: str, day: date
) -> dict[str, Any]:
    """Compare a day's heating forecast with the heating used."""
    start, end = day_bounds(day)
    forecast, made = await _forecast(hass, forecast_entity, start)
    actual = await _heating_energy(hass, heating_entity, start, end)
    return {
        "status": "ok",
        "accuracy": round(heating_accuracy(forecast, actual), 1),
        "forecast_kwh": round(forecast, 2),
        "actual_kwh": round(actual, 2),
        "error_kwh": round(forecast - actual, 2),
        "forecast_made": made.isoformat(),
    }


def _energy(state: State, attribute: str) -> float | None:
    if state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
        return None
    try:
        return float(state.attributes[attribute])
    except (KeyError, TypeError, ValueError):
        return None


async def _forecast(
    hass: HomeAssistant, entity_id: str, start: datetime
) -> tuple[float, datetime]:
    """The day's forecast energy as the day began, and when it was made.

    The last update before midnight gives it as tomorrow's energy. If there
    is none, the first update after midnight gives it as today's.
    """
    states = await get_instance(hass).async_add_executor_job(
        partial(
            history.get_significant_states,
            hass,
            start - HEATING_FORECAST_BEFORE,
            start + HEATING_FORECAST_AFTER,
            [entity_id],
            include_start_time_state=False,
            significant_changes_only=False,
            minimal_response=False,
            no_attributes=False,
        )
    )
    rows = sorted(states.get(entity_id, []), key=lambda s: s.last_updated)
    before = [
        (value, s.last_updated)
        for s in rows
        if s.last_updated < start
        and (value := _energy(s, HEATING_ENERGY_TOMORROW)) is not None
    ]
    if before:
        return before[-1]
    for state in rows:
        if state.last_updated >= start:
            value = _energy(state, HEATING_ENERGY_TODAY)
            if value is not None:
                return value, state.last_updated
    raise EvaluationError(f"No recorded heating forecast in {entity_id} for the day")


async def _heating_energy(
    hass: HomeAssistant, entity_id: str, start: datetime, end: datetime
) -> float:
    """Energy used by the heating, from an energy or a power sensor.

    Hourly statistics are kept for good, so old days can be scored too. An
    energy meter gives each hour's change; a power sensor gives each hour's
    mean, which in kW is the hour's energy in kWh.
    """
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        start,
        end,
        {entity_id},
        "hour",
        {"energy": UnitOfEnergy.KILO_WATT_HOUR, "power": UnitOfPower.KILO_WATT},
        {"change", "mean"},
    )
    hours = round((end - start).total_seconds() / 3600)
    values = []
    for row in stats.get(entity_id, []):
        if row.get("change") is not None:
            values.append(max(0.0, float(row["change"])))
        elif row.get("mean") is not None:
            values.append(max(0.0, float(row["mean"])))
    if len(values) < hours * MIN_COVERAGE:
        raise EvaluationError(
            f"Only {len(values)} of {hours} hourly statistics for {entity_id}"
        )
    # Spread the missing hours as the day's average.
    return sum(values) / len(values) * hours
