"""Hindsight evaluation of one day of energy use.

Pure Python, no Home Assistant imports, so it can be unit tested on its own.

All energy series are per time slot (normally 15 minutes) in kWh, all prices
in currency per kWh. Positive net energy means import from the grid, negative
means export.

The score compares three costs for the day:

* actual:   what the day really cost, from the grid meter.
* baseline: the same day with no battery and every movable load spread
            evenly over the day.
* optimal:  the cheapest possible day in hindsight, with the battery and the
            movable loads scheduled perfectly against the real prices.

score = (baseline - actual) / (baseline - optimal), clamped to 0..100 %.

Energy stored in the battery is valued at both ends of the day, so neither
draining the battery nor saving energy for the next day is free.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import heapq
import math
import time

SOC_STEP_KWH = 0.1
MOVABLE_CHUNK_KWH = 0.05
OPTIMISE_ROUNDS = 3
TOLERANCE = 0.5  # currency; differences smaller than this are noise


@dataclass
class Battery:
    """Battery limits and losses."""

    capacity_kwh: float
    min_kwh: float
    max_charge_kw: float
    max_discharge_kw: float
    round_trip_efficiency: float
    # Wear per kWh taken out of the battery, in currency. Makes a cycle worth
    # doing only when the price difference covers the wear as well.
    wear_cost: float = 0.0

    @property
    def eta(self) -> float:
        """Efficiency of one direction (charge or discharge)."""
        return math.sqrt(self.round_trip_efficiency)


@dataclass
class DayInput:
    """Everything needed to evaluate one day."""

    slot_hours: float
    grid_import: list[float]
    grid_export: list[float]
    battery_charge: list[float]
    battery_discharge: list[float]
    buy: list[float]
    sell: list[float]
    stored_start_kwh: float
    stored_end_kwh: float
    battery: Battery
    # Movable loads: actual energy per slot, and max energy per slot.
    movable: dict[str, list[float]] = field(default_factory=dict)
    movable_max: dict[str, float] = field(default_factory=dict)
    # Prices of the following day, used to value energy left at midnight.
    next_buy: list[float] | None = None
    next_sell: list[float] | None = None
    # How many slots later than it actually ran a movable load may run in the
    # optimum. None: any time of the day.
    movable_max_delay: int | None = None
    # Measured house use minus solar production, including movable loads.
    # When given, the battery's efficiency must be its grid-to-grid round trip,
    # so all battery losses are modelled rather than hidden in the house use.
    house_net: list[float] | None = None


@dataclass
class DayResult:
    """Outcome of an evaluation."""

    score: float
    actual_cost: float
    baseline_cost: float
    optimal_cost: float
    start_value: float
    end_value_actual: float
    end_value_optimal: float
    optimal_end_kwh: float
    movable_actual_cost: dict[str, float]
    movable_flat_cost: dict[str, float]
    battery_wear_actual: float = 0.0

    @property
    def possible_savings(self) -> float:
        """What perfect control could have saved compared with the baseline."""
        return self.baseline_cost - self.optimal_cost

    @property
    def achieved_savings(self) -> float:
        """What was actually saved compared with the baseline."""
        return self.baseline_cost - self.actual_cost

    @property
    def missed_savings(self) -> float:
        """How much more could have been saved."""
        return max(0.0, self.actual_cost - self.optimal_cost)


def slot_cost(net: float, buy: float, sell: float) -> float:
    """Cost of one slot's net grid energy."""
    return buy * net if net > 0 else sell * net


def grid_cost(net: list[float], buy: list[float], sell: list[float]) -> float:
    """Cost of a whole day of net grid energy."""
    return sum(slot_cost(n, b, s) for n, b, s in zip(net, buy, sell))


def storage_value_curve(
    buy: list[float],
    sell: list[float],
    house_load: list[float],
    battery: Battery,
    slot_hours: float,
) -> list[float]:
    """Value of the stored energy at the start of a day, for every battery state.

    value[s] is how much cheaper the day gets when it starts with s steps of
    energy above the minimum instead of an empty battery, with the battery
    run optimally against these prices and this house use. Energy left at the
    end of that day is counted at the day's cheapest import price after
    losses, a cautious estimate for the day after.
    """
    n_states = _n_states(battery)
    floor_price = min(buy, default=0.0) * battery.eta
    terminal = [-s * SOC_STEP_KWH * floor_price for s in range(n_states)]
    _, _, cost = _battery_dp(
        house_load, buy, sell, battery, slot_hours, battery.min_kwh, terminal
    )
    return [cost[0] - c for c in cost]


def _n_states(battery: Battery) -> int:
    return max(
        1, int((battery.capacity_kwh - battery.min_kwh) / SOC_STEP_KWH + 1e-9) + 1
    )


def _state(battery: Battery, stored_kwh: float, n_states: int) -> int:
    return min(
        n_states - 1, max(0, round((stored_kwh - battery.min_kwh) / SOC_STEP_KWH))
    )


def _battery_dp(
    net: list[float],
    buy: list[float],
    sell: list[float],
    battery: Battery,
    slot_hours: float,
    start_kwh: float,
    terminal: list[float],
) -> tuple[float, list[float], list[float]]:
    """Cheapest battery schedule for a fixed house net.

    Returns the cost from start_kwh, the grid flows of that schedule, and the
    cost for every possible start state.

    Dynamic programming over stored energy in SOC_STEP_KWH steps. terminal[s]
    is the cost (negative value) of ending in state s.
    """
    n_states = len(terminal)
    eta = battery.eta
    up = max(0, int(battery.max_charge_kw * slot_hours * eta / SOC_STEP_KWH + 1e-9))
    down = max(
        0, int(battery.max_discharge_kw * slot_hours / eta / SOC_STEP_KWH + 1e-9)
    )
    # Grid energy for each change in stored energy, by step offset.
    flow = {
        d: (d * SOC_STEP_KWH / eta if d > 0 else d * SOC_STEP_KWH * eta)
        for d in range(-down, up + 1)
    }
    wear = {
        d: (-d * SOC_STEP_KWH * battery.wear_cost if d < 0 else 0.0)
        for d in range(-down, up + 1)
    }
    slots = len(net)
    inf = float("inf")
    value = list(terminal)
    choice: list[list[int]] = [[0] * n_states for _ in range(slots)]
    for t in range(slots - 1, -1, -1):
        # Let other threads (Home Assistant's event loop) run between slots.
        time.sleep(0)
        b, s_price, base = buy[t], sell[t], net[t]
        new = [inf] * n_states
        pick = choice[t]
        for s in range(n_states):
            best, best_d = inf, 0
            for d in range(max(-down, -s), min(up, n_states - 1 - s) + 1):
                n = base + flow[d]
                c = (b * n if n > 0 else s_price * n) + wear[d] + value[s + d]
                if c < best:
                    best, best_d = c, d
            new[s] = best
            pick[s] = best_d
        value = new
    s = _state(battery, start_kwh, n_states)
    total = value[s]
    flows = []
    for t in range(slots):
        d = choice[t][s]
        flows.append(flow[d])
        s += d
    return total, flows, value


def _place_movable(
    actual: list[float],
    max_per_slot: float,
    max_delay: int | None,
    other_net: list[float],
    buy: list[float],
    sell: list[float],
) -> list[float]:
    """Put a movable load's energy into the cheapest allowed slots.

    Energy the load actually used in slot u may run in any slot up to
    u + max_delay: earlier is fine (heating ahead), much later is not (the
    hot water was already needed). Energy is handled in order of its
    deadline, each piece going to the cheapest open slot before it.
    """
    slots = len(actual)
    placed = [0.0] * slots
    net = list(other_net)

    def marginal(t: int) -> float:
        # Using exported energy costs the lost export price, beyond that the buy price.
        return sell[t] if net[t] + 1e-9 < 0 else buy[t]

    chunks: list[tuple[int, float]] = []
    for used_at, energy in enumerate(actual):
        deadline = slots - 1
        if max_delay is not None:
            deadline = min(deadline, used_at + max_delay)
        while energy > 1e-9:
            chunk = min(MOVABLE_CHUNK_KWH, energy)
            chunks.append((deadline, chunk))
            energy -= chunk
    chunks.sort()

    heap: list[tuple[float, int]] = []
    opened = 0
    leftover = 0.0
    for deadline, chunk in chunks:
        while opened <= deadline:
            heapq.heappush(heap, (marginal(opened), opened))
            opened += 1
        while chunk > 1e-9:
            if not heap:
                leftover += chunk
                break
            cost, t = heapq.heappop(heap)
            room = max_per_slot - placed[t]
            if room <= 1e-9:
                continue
            if marginal(t) > cost + 1e-12:
                heapq.heappush(heap, (marginal(t), t))  # got dearer since queued
                continue
            amount = min(chunk, room)
            if net[t] < -1e-9:
                amount = min(amount, -net[t])
            placed[t] += amount
            net[t] += amount
            chunk -= amount
            if max_per_slot - placed[t] > 1e-9:
                heapq.heappush(heap, (marginal(t), t))
    if leftover > 1e-9:
        # Not enough room: keep the rest where it actually ran.
        total = sum(actual)
        for t in range(slots):
            placed[t] += leftover * actual[t] / total
    return placed


def evaluate(day: DayInput) -> DayResult:
    """Score one day."""
    slots = len(day.buy)
    bat = day.battery
    movable_total = [
        sum(values[t] for values in day.movable.values()) for t in range(slots)
    ]
    # House use that cannot be moved, as net grid energy without the battery.
    # House use that cannot be moved, net of solar. Preferably measured; else
    # derived from the grid and battery meters, which then also holds any
    # battery losses the battery meters do not see.
    if day.house_net is not None:
        fixed = [day.house_net[t] - movable_total[t] for t in range(slots)]
    else:
        fixed = [
            day.grid_import[t]
            - day.grid_export[t]
            + day.battery_discharge[t]
            - day.battery_charge[t]
            - movable_total[t]
            for t in range(slots)
        ]
    house_load = [fixed[t] + movable_total[t] for t in range(slots)]

    # Value of the stored energy at the start (with this day's prices) and at
    # the end (with the next day's prices, falling back to this day's).
    n_states = _n_states(bat)
    start_curve = storage_value_curve(
        day.buy, day.sell, house_load, bat, day.slot_hours
    )
    start_value = start_curve[_state(bat, day.stored_start_kwh, n_states)]
    next_buy = day.next_buy or day.buy
    next_sell = day.next_sell or day.sell
    end_curve = storage_value_curve(
        next_buy,
        next_sell,
        _resample(house_load, len(next_buy)),
        bat,
        day.slot_hours,
    )
    terminal = [-v for v in end_curve]

    def end_value(stored: float) -> float:
        return end_curve[_state(bat, stored, n_states)]

    actual_net = [day.grid_import[t] - day.grid_export[t] for t in range(slots)]
    end_value_actual = end_value(day.stored_end_kwh)
    wear_actual = sum(day.battery_discharge) * bat.wear_cost
    actual = (
        grid_cost(actual_net, day.buy, day.sell)
        + wear_actual
        + start_value
        - end_value_actual
    )

    flat = {name: [sum(values) / slots] * slots for name, values in day.movable.items()}
    baseline_net = [fixed[t] + sum(v[t] for v in flat.values()) for t in range(slots)]
    baseline = grid_cost(baseline_net, day.buy, day.sell)

    # Optimum: alternate between placing movable loads and scheduling the battery.
    placement = dict(flat)
    battery_flows = [0.0] * slots
    best_cost = math.inf
    best_flows = battery_flows
    rounds = OPTIMISE_ROUNDS if day.movable else 1
    for _ in range(rounds):
        for name, values in day.movable.items():
            others = [
                fixed[t]
                + battery_flows[t]
                + sum(v[t] for n, v in placement.items() if n != name)
                for t in range(slots)
            ]
            placement[name] = _place_movable(
                values,
                max(day.movable_max.get(name, 0.0), max(values, default=0.0)),
                day.movable_max_delay,
                others,
                day.buy,
                day.sell,
            )
        net = [fixed[t] + sum(v[t] for v in placement.values()) for t in range(slots)]
        cost, battery_flows, _ = _battery_dp(
            net,
            day.buy,
            day.sell,
            bat,
            day.slot_hours,
            day.stored_start_kwh,
            terminal,
        )
        if cost >= best_cost - 1e-6:
            break  # moving the loads again no longer helps
        best_cost, best_flows = cost, battery_flows
    optimal = best_cost + start_value

    stored = day.stored_start_kwh
    for f in best_flows:
        stored += f * bat.eta if f > 0 else f / bat.eta
    optimal_end = min(bat.capacity_kwh, max(bat.min_kwh, stored))

    return DayResult(
        score=compute_score(actual, baseline, optimal),
        actual_cost=actual,
        baseline_cost=baseline,
        optimal_cost=min(optimal, actual),
        start_value=start_value,
        end_value_actual=end_value_actual,
        end_value_optimal=end_value(optimal_end),
        optimal_end_kwh=optimal_end,
        movable_actual_cost={
            n: grid_cost(v, day.buy, day.buy) for n, v in day.movable.items()
        },
        movable_flat_cost={n: grid_cost(v, day.buy, day.buy) for n, v in flat.items()},
        battery_wear_actual=wear_actual,
    )


def compute_score(actual: float, baseline: float, optimal: float) -> float:
    """Share of the possible savings that was achieved, in percent."""
    possible = baseline - optimal
    missed = actual - optimal
    if missed <= TOLERANCE:
        return 100.0
    if possible <= TOLERANCE:
        return 0.0
    return max(0.0, min(100.0, (baseline - actual) / possible * 100.0))


def _resample(values: list[float], length: int) -> list[float]:
    """Stretch or shrink a series (e.g. a 92 or 100 slot DST day) to length."""
    if not values or len(values) == length:
        return list(values)
    return [
        values[min(len(values) - 1, i * len(values) // length)] for i in range(length)
    ]
