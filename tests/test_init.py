"""Tests for setup, the sensor and the evaluate action."""

from datetime import timedelta
from unittest.mock import patch

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from homeassistant.core import HomeAssistant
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


async def setup(hass: HomeAssistant, catch_up: bool = True) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Evaluator",
        unique_id=DOMAIN,
        data={"grid_import": "sensor.imp", "price_sensor": "sensor.price"},
    )
    entry.add_to_hass(hass)
    with patch(
        "custom_components.evaluator.async_build_day", side_effect=simple_day
    ) as build:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        # Nothing is evaluated while the system is starting.
        assert build.call_count == 0
        if catch_up:
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=11))
            await hass.async_block_till_done()
            assert build.call_count == 1
    return entry


async def test_setup_scores_yesterday_after_a_delay(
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


async def test_no_work_before_the_delay(evaluator_hass: HomeAssistant, freezer) -> None:
    hass = evaluator_hass
    freezer.move_to("2026-12-09T12:00:00+00:00")
    await setup(hass, catch_up=False)
    with patch(
        "custom_components.evaluator.async_build_day", side_effect=simple_day
    ) as build:
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=9))
        await hass.async_block_till_done()
    assert build.call_count == 0
    assert hass.states.get("sensor.evaluator_utilisation_score").state == "unknown"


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
