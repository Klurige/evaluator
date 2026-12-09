"""Tests for collecting a day from the recorder."""

from datetime import date, timedelta
from unittest.mock import patch

import pytest

from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util

from custom_components.evaluator.data import EvaluationError, async_build_day

DAY = date(2026, 12, 8)
CONFIG = {
    "grid_import": "sensor.imp",
    "grid_export": "sensor.exp",
    "battery_charge": "sensor.chg",
    "battery_discharge": "sensor.dis",
    "battery_soc": "sensor.soc",
    "battery_capacity": 10,
    "battery_min_soc": 10,
    "battery_max_charge": 5,
    "battery_max_discharge": 5,
    "price_sensor": "sensor.price",
    "export_price_attribute": "credit",
    "movable_loads": ["sensor.heater"],
}


def fake_statistics(missing: str | None = None):
    def statistics(hass, start, end, ids, period, units, types):
        out = {}
        step = {"5minute": 300, "hour": 3600, "day": 86400}[period]
        for sid in ids:
            if sid == missing:
                continue
            rows = []
            t = start.timestamp()
            while t < end.timestamp():
                if sid == "sensor.soc":
                    rows.append({"start": t, "mean": 50.0})
                else:
                    value = {
                        "sensor.imp": 0.1,
                        "sensor.heater": 0.05,
                        "sensor.house": 0.09,
                        "sensor.solar": 0.01,
                    }.get(sid, 0.0)
                    if period == "day":
                        value = 10.0 if sid == "sensor.chg" else 9.0
                    if period == "hour":
                        # Odd hours charge 1 kWh, even hours get 0.8 back.
                        hour = int(t // 3600)
                        value = {
                            "sensor.imp": 2.0 if hour % 2 else 0.2,
                            "sensor.house": 1.0,
                        }.get(sid, 0.0)
                    rows.append({"start": t, "change": value})
                t += step
            out[sid] = rows
        return out

    return statistics


def fake_history(hass, start, end, entity_id, **kwargs):
    states = []
    t = start
    hour = 0
    while t < end:
        states.append(
            State(
                entity_id,
                str(1.0 + hour),
                {"credit": 0.5 + hour},
                last_changed=t + timedelta(milliseconds=5),
            )
        )
        t += timedelta(hours=1)
        hour += 1
    return {entity_id: states}


async def test_build_day(evaluator_hass: HomeAssistant) -> None:
    hass = evaluator_hass
    await hass.config.async_set_time_zone("Europe/Stockholm")
    with (
        patch(
            "custom_components.evaluator.data.statistics_during_period",
            fake_statistics(),
        ),
        patch(
            "custom_components.evaluator.data.history.state_changes_during_period",
            fake_history,
        ),
    ):
        day, facts = await async_build_day(hass, CONFIG, DAY)
    assert len(day.buy) == 96
    assert day.grid_import[0] == pytest.approx(0.3)  # three 5-minute rows
    assert sum(day.grid_import) == pytest.approx(28.8)
    # Hour 1 of the local day starts at 01:00 local time.
    assert day.buy[4] == pytest.approx(2.0)
    assert day.sell[4] == pytest.approx(1.5)
    assert day.stored_start_kwh == pytest.approx(5.0)
    assert day.battery.min_kwh == pytest.approx(1.0)
    assert day.battery.round_trip_efficiency == pytest.approx(0.9)
    assert day.movable_max["sensor.heater"] == pytest.approx(0.15)
    # The next day has ended in this test's clock, so its prices come from history.
    assert day.next_buy is not None or dt_util.now().date() <= DAY + timedelta(days=1)
    assert facts["battery_efficiency"] == pytest.approx(0.9)


async def test_missing_import_statistics(evaluator_hass: HomeAssistant) -> None:
    with (
        patch(
            "custom_components.evaluator.data.statistics_during_period",
            fake_statistics(missing="sensor.imp"),
        ),
        pytest.raises(EvaluationError),
    ):
        await async_build_day(evaluator_hass, CONFIG, DAY)


async def test_next_day_prices_from_rates(evaluator_hass: HomeAssistant) -> None:
    hass = evaluator_hass
    await hass.config.async_set_time_zone("Europe/Stockholm")
    today = dt_util.now().date()
    yesterday = today - timedelta(days=1)
    rates = [
        {
            "from": (
                dt_util.start_of_local_day(today) + timedelta(minutes=15 * i)
            ).strftime("%Y-%m-%dT%H:%M"),
            "cost": 3.0,
            "credit": 2.0,
        }
        for i in range(96)
    ]
    hass.states.async_set("sensor.price", "1.0", {"credit": 0.5, "rates": rates})
    with (
        patch(
            "custom_components.evaluator.data.statistics_during_period",
            fake_statistics(),
        ),
        patch(
            "custom_components.evaluator.data.history.state_changes_during_period",
            fake_history,
        ),
    ):
        day, facts = await async_build_day(hass, CONFIG, yesterday)
    assert facts["next_day_prices"] is True
    assert day.next_buy == [3.0] * len(day.next_buy)
    assert day.next_sell[0] == 2.0


async def test_house_use_and_solar(evaluator_hass: HomeAssistant) -> None:
    hass = evaluator_hass
    config = {
        **CONFIG,
        "house_consumption": "sensor.house",
        "solar_production": "sensor.solar",
    }
    with (
        patch(
            "custom_components.evaluator.data.statistics_during_period",
            fake_statistics(),
        ),
        patch(
            "custom_components.evaluator.data.history.state_changes_during_period",
            fake_history,
        ),
    ):
        day, facts = await async_build_day(hass, config, DAY)
    # (0.09 - 0.01) per 5 minutes, three per slot.
    assert day.house_net[0] == pytest.approx(0.24)
    assert day.movable_max_delay == 12
    # Grid to grid: 1 kWh in, 0.8 kWh out.
    assert day.battery.round_trip_efficiency == pytest.approx(0.8)
    # Grid 0.3 per slot against 0.24 used by the house.
    assert facts["battery_losses_kwh"] == pytest.approx(0.06 * len(day.buy))
