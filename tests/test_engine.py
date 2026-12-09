"""Tests for the scoring engine."""

import pytest

from custom_components.evaluator.engine import (
    Battery,
    DayInput,
    compute_score,
    evaluate,
)

SLOTS = 8  # a short "day" of 8 one-hour slots keeps the tests readable
CHEAP, DEAR = 1.0, 3.0
BUY = [CHEAP] * 4 + [DEAR] * 4
SELL = [p - 0.5 for p in BUY]


def battery(capacity: float = 4.0) -> Battery:
    return Battery(
        capacity_kwh=capacity,
        min_kwh=0.0,
        max_charge_kw=1.0,
        max_discharge_kw=1.0,
        round_trip_efficiency=1.0,
    )


def day(**kwargs) -> DayInput:
    values = {
        "slot_hours": 1.0,
        "grid_import": [1.0] * SLOTS,
        "grid_export": [0.0] * SLOTS,
        "battery_charge": [0.0] * SLOTS,
        "battery_discharge": [0.0] * SLOTS,
        "buy": BUY,
        "sell": SELL,
        "stored_start_kwh": 0.0,
        "stored_end_kwh": 0.0,
        "battery": battery(),
    }
    values.update(kwargs)
    return DayInput(**values)


def test_nothing_to_win_scores_100():
    result = evaluate(day(battery=battery(0.0)))
    assert result.actual_cost == pytest.approx(result.baseline_cost)
    assert result.score == 100.0


def test_unused_battery_scores_0():
    result = evaluate(day())
    # 1 kWh/h for 8 hours: 4 cheap + 4 dear = 16
    assert result.actual_cost == pytest.approx(16.0)
    assert result.baseline_cost == pytest.approx(16.0)
    # Best: buy 2 kWh/h in the cheap hours, cover the dear hours from the battery.
    assert result.optimal_cost == pytest.approx(8.0)
    assert result.score == 0.0


def test_perfect_battery_use_scores_100():
    result = evaluate(
        day(
            grid_import=[2.0] * 4 + [0.0] * 4,
            battery_charge=[1.0] * 4 + [0.0] * 4,
            battery_discharge=[0.0] * 4 + [1.0] * 4,
        )
    )
    assert result.actual_cost == pytest.approx(8.0)
    assert result.score == 100.0


def test_half_the_savings_scores_50():
    result = evaluate(
        day(
            grid_import=[2.0] * 2 + [1.0] * 4 + [0.0] * 2,
            battery_charge=[1.0] * 2 + [0.0] * 6,
            battery_discharge=[0.0] * 6 + [1.0] * 2,
        )
    )
    assert result.score == pytest.approx(50.0)


def test_movable_load_baseline_is_flat():
    heater = [0.0] * SLOTS
    heater[0] = 4.0  # all heating in the first, cheap hour
    result = evaluate(
        day(
            battery=battery(0.0),
            grid_import=[1.0 + h for h in heater],
            movable={"heater": heater},
            movable_max={"heater": 4.0},
        )
    )
    # Flat: 0.5 kWh/h at an average price of 2.0 -> 8; actual 4 at 1.0 -> 4.
    assert result.movable_flat_cost["heater"] == pytest.approx(8.0)
    assert result.movable_actual_cost["heater"] == pytest.approx(4.0)
    assert result.score == 100.0


def test_movable_load_at_dear_hours_scores_0():
    heater = [0.0] * 4 + [1.0] * 4
    result = evaluate(
        day(
            battery=battery(0.0),
            grid_import=[1.0 + h for h in heater],
            movable={"heater": heater},
            movable_max={"heater": 1.0},
        )
    )
    assert result.actual_cost > result.baseline_cost
    assert result.score == 0.0


def test_energy_left_for_a_dear_next_day_is_credited():
    # Charge 4 kWh at the end of the day; the next day is dear all day.
    result = evaluate(
        day(
            buy=[CHEAP] * SLOTS,
            sell=[CHEAP - 0.5] * SLOTS,
            grid_import=[1.0] * 4 + [2.0] * 4,
            battery_charge=[0.0] * 4 + [1.0] * 4,
            stored_end_kwh=4.0,
            next_buy=[DEAR] * SLOTS,
            next_sell=[DEAR - 0.5] * SLOTS,
        )
    )
    assert result.end_value_actual > 0
    assert result.actual_cost < result.baseline_cost
    assert result.score == 100.0


def test_energy_used_from_the_start_is_charged():
    # Starting full and draining the battery is not free.
    result = evaluate(
        day(
            buy=[DEAR] * SLOTS,
            sell=[DEAR - 0.5] * SLOTS,
            grid_import=[0.0] * 4 + [1.0] * 4,
            battery_discharge=[1.0] * 4 + [0.0] * 4,
            stored_start_kwh=4.0,
        )
    )
    assert result.start_value > 0
    assert result.actual_cost == pytest.approx(result.baseline_cost, abs=0.01)


@pytest.mark.parametrize(
    ("actual", "baseline", "optimal", "expected"),
    [
        (10.0, 20.0, 10.0, 100.0),
        (15.0, 20.0, 10.0, 50.0),
        (25.0, 20.0, 10.0, 0.0),
        (10.2, 10.3, 10.0, 100.0),  # within tolerance
        (12.0, 10.1, 10.0, 0.0),  # nothing possible, but money lost
        (9.0, 20.0, 10.0, 100.0),  # beat the model: clamped
    ],
)
def test_compute_score(actual, baseline, optimal, expected):
    assert compute_score(actual, baseline, optimal) == pytest.approx(expected)


def test_movable_load_may_not_run_much_later():
    # The heater ran in the first (cheap) half; the dear half cannot help.
    # Prices fall at the very end of the day, but too late to be used.
    buy = [2.0] * 4 + [3.0] * 3 + [0.5]
    heater = [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    common = {
        "battery": battery(0.0),
        "buy": buy,
        "sell": [p - 0.4 for p in buy],
        "grid_import": [1.0 + h for h in heater],
        "movable": {"heater": heater},
        "movable_max": {"heater": 1.0},
    }
    free = evaluate(day(**common))
    limited = evaluate(day(**common, movable_max_delay=2))
    # Free: the heater moves to the last, cheapest slot.
    # House: 4 x 2.0 + 3 x 3.0 + 0.5 = 17.5, heater 1 kWh at 0.5.
    assert free.optimal_cost == pytest.approx(18.0)
    # Limited to 2 slots later: it stays at 2.0, as it actually ran.
    assert limited.optimal_cost == pytest.approx(limited.actual_cost)
    assert limited.score == 100.0
    assert free.score < 100.0


def test_movable_load_may_run_earlier():
    buy = [1.0] + [3.0] * 7
    heater = [0.0] * 7 + [1.0]
    result = evaluate(
        day(
            battery=battery(0.0),
            buy=buy,
            sell=[p - 0.4 for p in buy],
            grid_import=[1.0 + h for h in heater],
            movable={"heater": heater},
            movable_max={"heater": 1.0},
            movable_max_delay=2,
        )
    )
    # Heating in the first slot instead of the last saves 2.0.
    assert result.optimal_cost == pytest.approx(result.actual_cost - 2.0)


def test_baseline_uses_measured_house_use():
    # The battery meters count on the battery side: 1.0 kWh from the grid is
    # counted as 0.95 charged, and 0.95 counted as discharged gives the house
    # only 0.8. Those inverter losses look like house use.
    grid = [2.0] * 4 + [0.075] * 4
    charge = [0.95] * 4 + [0.0] * 4
    discharge = [0.0] * 4 + [0.95] * 4
    house = [1.0] * 4 + [0.875] * 4
    without = evaluate(
        day(grid_import=grid, battery_charge=charge, battery_discharge=discharge)
    )
    measured = evaluate(
        day(
            grid_import=grid,
            battery_charge=charge,
            battery_discharge=discharge,
            house_net=house,
        )
    )
    # The baseline no longer pays for the battery's losses.
    assert measured.baseline_cost == pytest.approx(4 * 1.0 + 4 * 0.875 * 3.0)
    assert measured.baseline_cost < without.baseline_cost


def test_wear_cost_stops_cycling_for_small_margins():
    # Cheap 1.0, dear 1.2: lossless cycling saves 0.2 per kWh.
    buy = [1.0] * 4 + [1.2] * 4
    common = {"buy": buy, "sell": [p - 0.5 for p in buy]}
    free = evaluate(day(**common))
    worn = evaluate(
        day(
            **common,
            battery=Battery(
                capacity_kwh=4.0,
                min_kwh=0.0,
                max_charge_kw=1.0,
                max_discharge_kw=1.0,
                round_trip_efficiency=1.0,
                wear_cost=0.3,
            ),
        )
    )
    # Without wear, cycling 4 kWh is worth 0.8; with wear 0.3 > 0.2 it is not.
    assert free.optimal_cost == pytest.approx(free.baseline_cost - 0.8)
    assert worn.optimal_cost == pytest.approx(worn.baseline_cost)
    assert worn.score == 100.0


def test_wear_cost_is_charged_to_the_actual_day():
    wear = Battery(
        capacity_kwh=4.0,
        min_kwh=0.0,
        max_charge_kw=1.0,
        max_discharge_kw=1.0,
        round_trip_efficiency=1.0,
        wear_cost=0.5,
    )
    result = evaluate(
        day(
            battery=wear,
            grid_import=[2.0] * 4 + [0.0] * 4,
            battery_charge=[1.0] * 4 + [0.0] * 4,
            battery_discharge=[0.0] * 4 + [1.0] * 4,
        )
    )
    # Grid 8.0 plus 4 kWh of wear at 0.5.
    assert result.battery_wear_actual == pytest.approx(2.0)
    assert result.actual_cost == pytest.approx(10.0)
    # Still the best possible day: the 2.0 spread covers the wear.
    assert result.score == 100.0
