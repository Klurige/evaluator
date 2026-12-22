# Evaluator

A [Home Assistant](https://www.home-assistant.io/) integration that scores how
well your energy system was used yesterday: the battery, solar, and loads moved
to cheap hours. Every night at 00:10 it looks back at the day that just ended,
when all prices, solar production and consumption are known, and works out how
much better it could have been.

The result is four sensors, and two more for the [heating forecast](#heating-forecast):

* **Utilisation score**, in percent. 100% means the day could not have been
  run any cheaper.
* **Month score**, in percent: the month so far, as the money saved over the
  money that could have been saved, summed over the month's days. Each day
  counts by how much it had to win, so a day with only a few kronor at stake
  hardly moves it. This is the fairest headline number. Its attributes hold
  the month's totals.
* **Savings**, in your currency: how much cheaper the day was than the
  same day with no battery and no control. Negative if it cost more.
* **Missed savings**, in your currency: how much cheaper the day could have
  been. Like savings, and unlike the percentage, it can be added up, for
  example per month.

Most of the savings come from the obvious daily cycle of charging in cheap
hours and using the energy in expensive ones, which even a simple timer gets
right. So a score around 80% is what simple control achieves, and the last
points are the hard ones. On days with little to win, a few kronor move the
percentage a lot; look at the missed savings then.

## Heating forecast

If you set a heating forecast sensor and the heating's power or energy
sensor, two more sensors show how well the forecast matched the heating used:

* **Heating forecast accuracy**, in percent, for yesterday: the smaller of
  forecast and actual energy over the larger. 100% is a perfect forecast; a
  forecast of half or twice the actual energy gives 50%. Its attributes hold
  `forecast_kwh`, `actual_kwh`, `error_kwh` (forecast minus actual, so
  positive means the forecast was too high) and `forecast_made`.
* **Heating forecast month accuracy**, in percent: the month so far, as one
  minus the summed misses over the summed energy (the larger of forecast and
  actual per day). Each day counts by its heating, so mild days hardly move
  it. Its attributes hold the month's totals, including `error_kwh`, the
  month's bias.

The forecast is the one that held as the day began: the forecast sensor's
`energy_tomorrow_kwh` attribute in its last update before midnight, or, if
there is none, `energy_today_kwh` in its first update after midnight. This
fits `sensor.energy_advisor_heating_forecast`. The forecast sensor must be
recorded with its attributes. The actual energy comes from hourly long-term
statistics: an energy sensor's change, or a power sensor's mean.

## How the score is calculated

Three costs are worked out for the day, each as import cost minus export income:

| Cost | Meaning |
|---|---|
| **Actual** | What the day really cost, from the grid meter. |
| **Baseline** | The same day with no battery, and every movable load spread evenly over the 24 hours. |
| **Optimal** | The cheapest possible day in hindsight: the battery and the movable loads scheduled perfectly against the real prices, solar and consumption. |

```
score = (baseline − actual) / (baseline − optimal)     clamped to 0–100 %
```

The score is the share of the possible savings that was actually achieved.
Consumption that cannot be moved costs the same in all three, so it does not
dilute the score.

Details:

* **Prices** come from a price sensor whose state is the import price per kWh
  including all fees and taxes, and with an attribute (default `credit`) for
  the export price. The recorded history of that sensor gives the real prices
  for every 15 minutes of the day.
* **The battery** is limited by its capacity, minimum level and maximum charge
  and discharge power. Its round-trip efficiency is measured over the last 30
  days.
* **Battery wear (optional).** A cost per kWh taken out of the battery,
  charged to both the actual and the optimal day (the baseline has no
  battery). The optimum then only cycles the battery when the price
  difference covers both the losses and the wear, and the actual day pays for
  every cycle it made. A rough figure is the battery's price divided by the
  energy it delivers over its life. Since a battery also ages when unused, the
  wear caused by cycling is usually lower than that. 0 means wear is free.
* **House consumption (recommended).** Battery meters usually count on the
  battery side, so inverter losses and standby use look like house use, and
  the comparison without a battery would pay for them. With a house
  consumption sensor (and a solar sensor, if you have solar), all three costs
  use the measured house use, and the battery's efficiency is measured from
  the grid's side: what went in from the grid and solar against what came
  back to the house. Without it, the battery's own meters are used.
* **Energy in the battery at midnight has a value.** It is what that energy
  saves on the following day, found by running the same optimiser on that day's
  prices (from the price sensor's `rates` attribute). The value of the energy
  at the start of the day is charged and the value at the end is credited, for
  both the actual and the optimal day. So draining the battery is not free, and
  charging cheaply for an expensive next day counts as a saving.
* **Movable loads** are optional energy meters, for example a water heater. In
  the baseline their daily energy is spread evenly over the day. In the optimum
  they use the same energy, up to the highest power they have recently drawn,
  and may run earlier than they actually did, but at most 3 hours later: a
  water heater can heat ahead, but not after the hot water was used.
  Everything else counts as fixed consumption.
* Differences under 0.5 (in your currency) are treated as noise. A day with
  almost nothing to win scores 100% unless money was lost.

The score sensor's attributes show the three costs, the possible, achieved and missed
savings, the battery values, the measured efficiency, the battery wear cost,
and per movable load the
actual and evenly-spread cost. If a day cannot be evaluated, for example
because statistics are missing, the score is unknown and the `reason`
attribute says why.

### When the grid meter drops out

When a cumulative grid meter comes back after an outage, its first reading
holds everything used meanwhile, so the outage's total is known; only how it
was spread is not. The evaluator bridges such a gap, also across midnight:
the battery, solar and movable loads are metered on their own through it,
and the rest of the house is taken as steady, sized so that the total
matches. A house consumption sensor is not trusted during the gap, as it is
often calculated from the grid meter. The `grid_estimated_hours` attribute
says how much of the day was bridged. Hours next to an outage are left out
when measuring the battery's efficiency.

A gap can only be bridged once the meter is back. At 00:10 an outage that
is still going on leaves the day unscored, but the `evaluate` action can
score it later.

## Installation via HACS

1. In HACS, open the menu (⋮) → **Custom repositories**.
2. Add `https://github.com/Klurige/evaluator` with type **Integration**.
3. Search for **Evaluator** in HACS and download it.
4. Restart Home Assistant.
5. Go to **Settings → Devices & services → Add integration** and pick
   **Evaluator**. The sensors from the Energy dashboard are suggested.

## Evaluate a specific day

The action `evaluate` scores any day that has ended within the last nine days
(the time Home Assistant keeps 5-minute statistics) and returns the result.
Scoring yesterday also updates the sensors; any scored day of the current
month also counts in the month score, so earlier days can be filled in.

```yaml
action: evaluator.evaluate
data:
  date: "2026-12-08"
response_variable: result
```

## Development

```bash
pip install -r requirements.test.txt
pytest
```

## Releasing

Bump `version` in `custom_components/evaluator/manifest.json` and push to
`master`. When validation and tests pass, CI tags the commit and creates a
GitHub release that HACS picks up.
