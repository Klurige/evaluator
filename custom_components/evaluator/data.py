"""Collect one day of data from the recorder for the engine."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta
from functools import partial
import logging
from typing import Any

from homeassistant.components.recorder import get_instance, history
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfEnergy
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util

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
    CONF_HOUSE_CONSUMPTION,
    CONF_MOVABLE_LOADS,
    CONF_PRICE_SENSOR,
    CONF_SOLAR_PRODUCTION,
    DEFAULT_BATTERY_MIN_SOC,
    DEFAULT_EFFICIENCY,
    EFFICIENCY_DAYS,
    MAX_EFFICIENCY,
    MIN_EFFICIENCY,
    MOVABLE_MAX_DELAY_HOURS,
    MOVABLE_POWER_DAYS,
    PRICE_RATES_ATTRIBUTE,
    PRICE_RATES_COST,
    PRICE_RATES_FROM,
    SLOT_MINUTES,
)
from .engine import Battery, DayInput

_LOGGER = logging.getLogger(__name__)

SLOT_SECONDS = SLOT_MINUTES * 60
MIN_COVERAGE = 0.9


class EvaluationError(Exception):
    """The day cannot be evaluated, e.g. because data is missing."""


def day_bounds(day: date) -> tuple[datetime, datetime]:
    """Local midnight to local midnight, in UTC-aware datetimes."""
    start = dt_util.start_of_local_day(day)
    end = dt_util.start_of_local_day(day + timedelta(days=1))
    return start, end


async def async_build_day(
    hass: HomeAssistant, config: Mapping[str, Any], day: date
) -> tuple[DayInput, dict[str, Any]]:
    """Build the engine input for a local calendar day.

    Returns the input and some facts about it for the sensor's attributes.
    """
    start, end = day_bounds(day)
    slots = round((end - start).total_seconds() / SLOT_SECONDS)
    slot_hours = SLOT_MINUTES / 60

    grid_import = config[CONF_GRID_IMPORT]
    grid_export = config.get(CONF_GRID_EXPORT)
    charge = config.get(CONF_BATTERY_CHARGE)
    discharge = config.get(CONF_BATTERY_DISCHARGE)
    soc = config.get(CONF_BATTERY_SOC)
    movable_ids: list[str] = list(config.get(CONF_MOVABLE_LOADS) or [])
    house = config.get(CONF_HOUSE_CONSUMPTION)
    solar = config.get(CONF_SOLAR_PRODUCTION) if house else None
    energy_ids = {
        i for i in (grid_import, grid_export, charge, discharge, house, solar) if i
    }
    energy_ids.update(movable_ids)

    stats = await _statistics(hass, start, end, energy_ids, "5minute", {"change"})
    soc_stats = (
        await _statistics(hass, start, end, {soc}, "5minute", {"mean"}) if soc else {}
    )

    def series(statistic_id: str | None, required: bool = False) -> list[float]:
        if not statistic_id:
            return [0.0] * slots
        rows = stats.get(statistic_id, [])
        if len(rows) < slots * 3 * MIN_COVERAGE:
            if required or rows or statistic_id in movable_ids:
                raise EvaluationError(
                    f"Only {len(rows)} of {slots * 3} five-minute statistics for "
                    f"{statistic_id} on {day.isoformat()}"
                )
        return _bucket(rows, start, slots, "change")

    imports = series(grid_import, required=True)
    exports = series(grid_export)
    charges = series(charge)
    discharges = series(discharge)
    movable = {entity_id: series(entity_id) for entity_id in movable_ids}
    house_net = None
    if house:
        house_use = series(house, required=True)
        solar_production = series(solar)
        house_net = [u - p for u, p in zip(house_use, solar_production)]

    capacity = float(config.get(CONF_BATTERY_CAPACITY) or 0.0) if soc else 0.0
    min_kwh = (
        capacity
        * float(config.get(CONF_BATTERY_MIN_SOC, DEFAULT_BATTERY_MIN_SOC))
        / 100
    )
    stored_start = stored_end = min_kwh
    if soc and capacity > 0:
        rows = [r for r in soc_stats.get(soc, []) if r.get("mean") is not None]
        if not rows:
            raise EvaluationError(f"No statistics for {soc} on {day.isoformat()}")
        stored_start = float(rows[0]["mean"]) / 100 * capacity
        stored_end = float(rows[-1]["mean"]) / 100 * capacity

    if house:
        efficiency = await _grid_round_trip_efficiency(
            hass, grid_import, grid_export, house, solar, end
        )
    else:
        efficiency = await _battery_efficiency(hass, charge, discharge, end)
    battery = Battery(
        capacity_kwh=capacity,
        min_kwh=min_kwh,
        max_charge_kw=float(config.get(CONF_BATTERY_MAX_CHARGE) or 0.0),
        max_discharge_kw=float(config.get(CONF_BATTERY_MAX_DISCHARGE) or 0.0),
        round_trip_efficiency=efficiency,
        wear_cost=float(config.get(CONF_BATTERY_WEAR_COST) or 0.0),
    )

    price_sensor = config[CONF_PRICE_SENSOR]
    export_attribute = config.get(CONF_EXPORT_PRICE_ATTRIBUTE) or None
    buy, sell = await _price_history(
        hass, price_sensor, export_attribute, start, end, slots
    )
    next_start, next_end = day_bounds(day + timedelta(days=1))
    next_slots = round((next_end - next_start).total_seconds() / SLOT_SECONDS)
    next_prices = None
    if next_end <= dt_util.utcnow():
        try:
            next_prices = await _price_history(
                hass, price_sensor, export_attribute, next_start, next_end, next_slots
            )
        except EvaluationError:
            next_prices = None
    else:
        next_prices = _price_forecast(
            hass, price_sensor, export_attribute, next_start, next_slots
        )

    movable_max = await _movable_max(hass, movable, end)

    facts = {
        "battery_efficiency": round(efficiency, 3),
        "battery_start_kwh": round(stored_start, 2),
        "battery_end_kwh": round(stored_end, 2),
        "next_day_prices": next_prices is not None,
        "grid_import_kwh": round(sum(imports), 2),
        "grid_export_kwh": round(sum(exports), 2),
    }
    if house_net is not None:
        metered = sum(imports) - sum(exports) + sum(discharges) - sum(charges)
        facts["house_net_kwh"] = round(sum(house_net), 2)
        facts["battery_losses_kwh"] = round(metered - sum(house_net), 2)
    return (
        DayInput(
            slot_hours=slot_hours,
            grid_import=imports,
            grid_export=exports,
            battery_charge=charges,
            battery_discharge=discharges,
            buy=buy,
            sell=sell,
            stored_start_kwh=stored_start,
            stored_end_kwh=stored_end,
            battery=battery,
            movable=movable,
            movable_max=movable_max,
            movable_max_delay=round(MOVABLE_MAX_DELAY_HOURS * 60 / SLOT_MINUTES),
            house_net=house_net,
            next_buy=next_prices[0] if next_prices else None,
            next_sell=next_prices[1] if next_prices else None,
        ),
        facts,
    )


async def _statistics(
    hass: HomeAssistant,
    start: datetime,
    end: datetime,
    ids: set[str],
    period: str,
    types: set[str],
) -> dict[str, list[Mapping[str, Any]]]:
    if not ids:
        return {}
    return await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        start,
        end,
        ids,
        period,
        {"energy": UnitOfEnergy.KILO_WATT_HOUR},
        types,
    )


def _row_start(row: Mapping[str, Any]) -> float:
    value = row["start"]
    if isinstance(value, datetime):
        return value.timestamp()
    value = float(value)
    return value / 1000 if value > 1e11 else value


def _bucket(
    rows: list[Mapping[str, Any]], start: datetime, slots: int, key: str
) -> list[float]:
    out = [0.0] * slots
    origin = start.timestamp()
    for row in rows:
        index = int((_row_start(row) - origin) // SLOT_SECONDS)
        if 0 <= index < slots and row.get(key) is not None:
            out[index] += max(0.0, float(row[key]))
    return out


async def _battery_efficiency(
    hass: HomeAssistant, charge: str | None, discharge: str | None, end: datetime
) -> float:
    """Round-trip efficiency from the battery meters over the last days."""
    if not charge or not discharge:
        return DEFAULT_EFFICIENCY
    rows = await _statistics(
        hass,
        end - timedelta(days=EFFICIENCY_DAYS),
        end,
        {charge, discharge},
        "day",
        {"change"},
    )
    charged = sum(float(r.get("change") or 0) for r in rows.get(charge, []))
    discharged = sum(float(r.get("change") or 0) for r in rows.get(discharge, []))
    if charged < 1.0:
        return DEFAULT_EFFICIENCY
    return min(MAX_EFFICIENCY, max(MIN_EFFICIENCY, discharged / charged))


async def _grid_round_trip_efficiency(
    hass: HomeAssistant,
    grid_import: str,
    grid_export: str | None,
    house: str,
    solar: str | None,
    end: datetime,
) -> float:
    """Battery round trip seen from the grid, over the last days.

    Per hour, whatever the grid and solar delivered beyond the house's use
    went into the battery, and any shortfall came out of it. This includes
    inverter losses and standby use that the battery's own meters miss.
    """
    ids = {i for i in (grid_import, grid_export, house, solar) if i}
    rows = await _statistics(
        hass, end - timedelta(days=EFFICIENCY_DAYS), end, ids, "hour", {"change"}
    )

    def hourly(statistic_id: str | None) -> dict[float, float]:
        if not statistic_id:
            return {}
        return {
            _row_start(r): float(r.get("change") or 0)
            for r in rows.get(statistic_id, [])
        }

    imports, exports = hourly(grid_import), hourly(grid_export)
    used, produced = hourly(house), hourly(solar)
    into = out = 0.0
    for hour, house_use in used.items():
        if hour not in imports:
            continue
        battery = (
            imports[hour] - exports.get(hour, 0.0) + produced.get(hour, 0.0) - house_use
        )
        if battery > 0:
            into += battery
        else:
            out -= battery
    if into < 1.0:
        return DEFAULT_EFFICIENCY
    return min(MAX_EFFICIENCY, max(MIN_EFFICIENCY, out / into))


async def _movable_max(
    hass: HomeAssistant, movable: dict[str, list[float]], end: datetime
) -> dict[str, float]:
    """Highest energy per slot each movable load has used recently."""
    if not movable:
        return {}
    rows = await _statistics(
        hass,
        end - timedelta(days=MOVABLE_POWER_DAYS),
        end,
        set(movable),
        "5minute",
        {"change"},
    )
    result = {}
    for entity_id, day_values in movable.items():
        five_min = max(
            (float(r.get("change") or 0) for r in rows.get(entity_id, [])), default=0
        )
        result[entity_id] = max(five_min * SLOT_MINUTES / 5, max(day_values, default=0))
    return result


def _state_prices(state: State, export_attribute: str | None) -> tuple[float, float]:
    buy = float(state.state)
    sell = float(state.attributes[export_attribute]) if export_attribute else buy
    return buy, sell


async def _price_history(
    hass: HomeAssistant,
    entity_id: str,
    export_attribute: str | None,
    start: datetime,
    end: datetime,
    slots: int,
) -> tuple[list[float], list[float]]:
    """Import and export price per slot, from the price sensor's history."""
    states = await get_instance(hass).async_add_executor_job(
        partial(
            history.state_changes_during_period,
            hass,
            start,
            end,
            entity_id,
            no_attributes=False,
            include_start_time_state=True,
        )
    )
    points: list[tuple[float, float, float]] = []
    for state in states.get(entity_id, []):
        if state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            continue
        try:
            buy, sell = _state_prices(state, export_attribute)
        except (KeyError, TypeError, ValueError):
            continue
        points.append((state.last_changed.timestamp(), buy, sell))
    if not points:
        raise EvaluationError(f"No price history for {entity_id}")
    points.sort()
    buys, sells = [], []
    origin = start.timestamp()
    index = 0
    for slot in range(slots):
        # Prices change just after the slot boundary: sample the middle.
        at = origin + slot * SLOT_SECONDS + SLOT_SECONDS / 2
        while index + 1 < len(points) and points[index + 1][0] <= at:
            index += 1
        _, buy, sell = points[index]
        buys.append(buy)
        sells.append(sell)
    return buys, sells


def _price_forecast(
    hass: HomeAssistant,
    entity_id: str,
    export_attribute: str | None,
    start: datetime,
    slots: int,
) -> tuple[list[float], list[float]] | None:
    """Prices for a coming day, from the price sensor's rates attribute."""
    state = hass.states.get(entity_id)
    if state is None:
        return None
    rates = state.attributes.get(PRICE_RATES_ATTRIBUTE)
    if not isinstance(rates, list):
        return None
    by_slot: dict[int, tuple[float, float]] = {}
    origin = start.timestamp()
    for rate in rates:
        try:
            when = dt_util.parse_datetime(str(rate[PRICE_RATES_FROM]))
            if when is None:
                continue
            if when.tzinfo is None:
                when = when.replace(tzinfo=dt_util.get_default_time_zone())
            buy = float(rate[PRICE_RATES_COST])
            sell = float(rate[export_attribute]) if export_attribute else buy
        except (KeyError, TypeError, ValueError):
            continue
        index = int((when.timestamp() - origin) // SLOT_SECONDS)
        if 0 <= index < slots:
            by_slot[index] = (buy, sell)
    if len(by_slot) < slots * MIN_COVERAGE:
        return None
    buys, sells = [], []
    last = by_slot[min(by_slot)]
    for slot in range(slots):
        last = by_slot.get(slot, last)
        buys.append(last[0])
        sells.append(last[1])
    return buys, sells
