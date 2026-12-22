"""Constants for the Evaluator integration."""

from datetime import timedelta
from typing import Final

DOMAIN: Final = "evaluator"
DEFAULT_NAME: Final = "Evaluator"

CONF_GRID_IMPORT: Final = "grid_import"
CONF_GRID_EXPORT: Final = "grid_export"
CONF_BATTERY_CHARGE: Final = "battery_charge"
CONF_BATTERY_DISCHARGE: Final = "battery_discharge"
CONF_BATTERY_SOC: Final = "battery_soc"
CONF_BATTERY_CAPACITY: Final = "battery_capacity"
CONF_BATTERY_MIN_SOC: Final = "battery_min_soc"
CONF_BATTERY_MAX_CHARGE: Final = "battery_max_charge"
CONF_BATTERY_MAX_DISCHARGE: Final = "battery_max_discharge"
CONF_BATTERY_WEAR_COST: Final = "battery_wear_cost"
CONF_PRICE_SENSOR: Final = "price_sensor"
CONF_EXPORT_PRICE_ATTRIBUTE: Final = "export_price_attribute"
CONF_MOVABLE_LOADS: Final = "movable_loads"
CONF_HOUSE_CONSUMPTION: Final = "house_consumption"
CONF_SOLAR_PRODUCTION: Final = "solar_production"
CONF_HEATING_FORECAST: Final = "heating_forecast"
CONF_HEATING_USE: Final = "heating_use"

DEFAULT_EXPORT_PRICE_ATTRIBUTE: Final = "credit"
DEFAULT_BATTERY_MIN_SOC: Final = 5.0

# The price sensor's attribute with the coming day's prices, as a list of
# {"from": ISO time, "cost": import price, "credit": export price}.
PRICE_RATES_ATTRIBUTE: Final = "rates"
PRICE_RATES_FROM: Final = "from"
PRICE_RATES_COST: Final = "cost"

# The heating forecast sensor's attributes with the forecast energy in kWh
# for today and tomorrow.
HEATING_ENERGY_TODAY: Final = "energy_today_kwh"
HEATING_ENERGY_TOMORROW: Final = "energy_tomorrow_kwh"
# Where to look for the forecast that held as a day began.
HEATING_FORECAST_BEFORE: Final = timedelta(hours=6)
HEATING_FORECAST_AFTER: Final = timedelta(hours=1)

RUN_HOUR: Final = 0
RUN_MINUTE: Final = 10
CATCH_UP_DELAY: Final = 600  # seconds after start before a missed day is scored
SLOT_MINUTES: Final = 15
EFFICIENCY_DAYS: Final = 30
MOVABLE_POWER_DAYS: Final = 9  # short-term statistics are kept about 10 days
# A movable load may run at most this much later than it actually did.
MOVABLE_MAX_DELAY_HOURS: Final = 3
MIN_EFFICIENCY: Final = 0.6
MAX_EFFICIENCY: Final = 1.0
DEFAULT_EFFICIENCY: Final = 0.9

STORAGE_VERSION: Final = 1
HISTORY_DAYS: Final = 400  # daily results kept for monthly totals
SERVICE_EVALUATE: Final = "evaluate"
ATTR_DATE: Final = "date"
