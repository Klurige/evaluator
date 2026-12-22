"""Tests for setup, the sensor and the evaluate action."""

from datetime import timedelta
from unittest.mock import patch

import pytest

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.evaluator.const import DOMAIN
from custom_components.evaluator.data import EvaluationError
from custom_components.evaluator.engine import Battery, DayInput

SLOTS = 96


def simple_day(*args, **kwargs):
    buy = [1.0] * 48 + [3.0] * 48
    return (
        DayInput(
            slot_hours=0.25,
            grid_import=[0.25] * SLOTS,
            grid_export=[0.0] * SLOTS,
            battery_charge=[0.0] * SLOTS,
            battery_discharge=[0.0] * SLOTS,
            buy=buy,
            sell=[p - 0.5 for p in buy],
            stored_start_kwh=0.0,
            stored_end_kwh=0.0,
            battery=Battery(0.0, 0.0, 0.0, 0.0, 0.9),
        ),
        {"battery_efficiency": 0.9},
    )


async def setup(hass: HomeAssistant, boot: bool = False) -> MockConfigEntry:
    """Set up the integration, either at boot or while Home Assistant runs."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Evaluator",
        unique_id=DOMAIN,
        data={"grid_import": "sensor.imp", "price_sensor": "sensor.price"},
    )
    entry.add_to_hass(hass)
    if boot:
        hass.set_state(CoreState.not_running)
    with patch("custom_components.evaluator.async_build_day", side_effect=simple_day):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def test_added_while_running_scores_yesterday_at_once(
    evaluator_hass: HomeAssistant, freezer
) -> None:
    hass = evaluator_hass
    # After the nightly run time, so a missed day is caught up on.
    freezer.move_to("2026-12-09T12:00:00+00:00")
    await setup(hass)
    state = hass.states.get("sensor.evaluator_utilisation_score")
    assert state is not None
    assert state.state == "100.0"
    yesterday = dt_util.now().date() - timedelta(days=1)
    assert state.attributes["date"] == yesterday.isoformat()
    assert state.attributes["actual_cost"] == state.attributes["baseline_cost"]
    saved = hass.states.get("sensor.evaluator_savings")
    assert float(saved.state) == state.attributes["achieved_savings"]
    assert saved.attributes["unit_of_measurement"] == hass.config.currency
    missed = hass.states.get("sensor.evaluator_missed_savings")
    assert missed.state == "0.0"
    assert missed.attributes["unit_of_measurement"] == hass.config.currency
    assert missed.attributes["date"] == yesterday.isoformat()


async def test_at_boot_waits_before_scoring(
    evaluator_hass: HomeAssistant, freezer
) -> None:
    hass = evaluator_hass
    freezer.move_to("2026-12-09T12:00:00+00:00")
    await setup(hass, boot=True)
    with patch(
        "custom_components.evaluator.async_build_day", side_effect=simple_day
    ) as build:
        hass.set_state(CoreState.running)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=9))
        await hass.async_block_till_done()
        assert build.call_count == 0
        assert hass.states.get("sensor.evaluator_utilisation_score").state == "unknown"
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=11))
        await hass.async_block_till_done()
        assert build.call_count == 1
    assert hass.states.get("sensor.evaluator_utilisation_score").state == "100.0"


async def test_evaluate_action_returns_result(
    evaluator_hass: HomeAssistant, freezer
) -> None:
    hass = evaluator_hass
    freezer.move_to("2026-12-09T12:00:00+00:00")
    await setup(hass)
    day = dt_util.now().date() - timedelta(days=3)
    with patch("custom_components.evaluator.async_build_day", side_effect=simple_day):
        response = await hass.services.async_call(
            DOMAIN,
            "evaluate",
            {"date": day.isoformat()},
            blocking=True,
            return_response=True,
        )
    assert response["Evaluator"]["date"] == day.isoformat()
    assert response["Evaluator"]["status"] == "ok"
    # An older day does not replace the sensor's result for yesterday.
    state = hass.states.get("sensor.evaluator_utilisation_score")
    assert state.attributes["date"] != day.isoformat()


async def test_missing_data_makes_score_unknown(
    evaluator_hass: HomeAssistant, freezer
) -> None:
    hass = evaluator_hass
    freezer.move_to("2026-12-09T12:00:00+00:00")
    await setup(hass)
    with patch(
        "custom_components.evaluator.async_build_day",
        side_effect=EvaluationError("no statistics"),
    ):
        await hass.services.async_call(DOMAIN, "evaluate", {}, blocking=True)
    state = hass.states.get("sensor.evaluator_utilisation_score")
    assert state.state == "unknown"
    assert state.attributes["reason"] == "no statistics"


async def test_month_score_weights_days_by_what_they_had_to_win(
    evaluator_hass: HomeAssistant, freezer
) -> None:
    hass = evaluator_hass
    freezer.move_to("2026-12-11T12:00:00+00:00")
    entry = await setup(hass)
    evaluator = entry.runtime_data
    # A big day: 45 of 50 saved; a small day: 1 of 4 saved.
    evaluator.history.clear()
    big = {
        "date": "2026-12-03",
        "status": "ok",
        "achieved_savings": 45.0,
        "possible_savings": 50.0,
        "missed_savings": 5.0,
    }
    small = {
        "date": "2026-12-10",
        "status": "ok",
        "achieved_savings": 1.0,
        "possible_savings": 4.0,
        "missed_savings": 3.0,
    }
    last_month = {
        "date": "2026-11-30",
        "status": "ok",
        "achieved_savings": 0.0,
        "possible_savings": 100.0,
        "missed_savings": 100.0,
    }
    await evaluator.async_record(big)
    await evaluator.async_record(last_month)
    await evaluator.async_publish({**small, "score": 25.0})
    await hass.async_block_till_done()
    state = hass.states.get("sensor.evaluator_month_score")
    # (45 + 1) / (50 + 4) = 85.2 %, not the average of 90 % and 25 %.
    assert float(state.state) == pytest.approx(85.2)
    assert state.attributes["month"] == "2026-12"
    assert state.attributes["days"] == 2
    assert state.attributes["missed_savings"] == pytest.approx(8.0)


async def test_history_survives_a_restart(
    evaluator_hass: HomeAssistant, freezer
) -> None:
    hass = evaluator_hass
    freezer.move_to("2026-12-11T12:00:00+00:00")
    entry = await setup(hass)
    await entry.runtime_data.async_record(
        {
            "date": "2026-12-02",
            "status": "ok",
            "achieved_savings": 10.0,
            "possible_savings": 20.0,
            "missed_savings": 10.0,
        }
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert "2026-12-02" in entry.runtime_data.history


async def test_heating_forecast_sensors(evaluator_hass: HomeAssistant, freezer) -> None:
    hass = evaluator_hass
    freezer.move_to("2026-12-11T12:00:00+00:00")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Evaluator",
        unique_id=DOMAIN,
        data={
            "grid_import": "sensor.imp",
            "price_sensor": "sensor.price",
            "heating_forecast": "sensor.heating_forecast",
            "heating_use": "sensor.heating_power",
        },
    )
    entry.add_to_hass(hass)
    heating = {
        "status": "ok",
        "accuracy": 80.0,
        "forecast_kwh": 16.0,
        "actual_kwh": 20.0,
        "error_kwh": -4.0,
        "forecast_made": "2026-12-09T23:45:05+01:00",
    }
    with (
        patch("custom_components.evaluator.async_build_day", side_effect=simple_day),
        patch(
            "custom_components.evaluator.async_heating_day", return_value=dict(heating)
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    evaluator = entry.runtime_data
    await evaluator.async_record(
        {
            "date": "2026-12-03",
            "status": "error",
            "reason": "no prices",
            "heating": {**heating, "forecast_kwh": 50.0, "actual_kwh": 40.0},
        }
    )
    await hass.async_block_till_done()

    day = hass.states.get("sensor.evaluator_heating_forecast_accuracy")
    assert day.state == "80.0"
    assert day.attributes["date"] == "2026-12-10"
    assert day.attributes["error_kwh"] == -4.0
    month = hass.states.get("sensor.evaluator_heating_forecast_month_accuracy")
    # A day counts for the heating even when its cost could not be scored.
    # 1 - (4 + 10) / (20 + 50)
    assert float(month.state) == pytest.approx(80.0)
    assert month.attributes["days"] == 2
    assert month.attributes["error_kwh"] == pytest.approx(6.0)


async def test_no_heating_sensors_unless_configured(
    evaluator_hass: HomeAssistant, freezer
) -> None:
    hass = evaluator_hass
    freezer.move_to("2026-12-11T12:00:00+00:00")
    await setup(hass)
    assert hass.states.get("sensor.evaluator_heating_forecast_accuracy") is None
