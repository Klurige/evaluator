"""The Evaluator integration: how well was the energy system used yesterday?"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import (
    CALLBACK_TYPE,
    CoreState,
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.event import async_call_later, async_track_time_change
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .const import (
    ATTR_DATE,
    CATCH_UP_DELAY,
    CONF_HEATING_FORECAST,
    CONF_HEATING_USE,
    DOMAIN,
    HISTORY_DAYS,
    RUN_HOUR,
    RUN_MINUTE,
    SERVICE_EVALUATE,
    STORAGE_VERSION,
)
from .data import EvaluationError, async_build_day
from .engine import TOLERANCE, evaluate
from .heating import async_heating_day, month_heating_accuracy

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type EvaluatorConfigEntry = ConfigEntry[Evaluator]


class Evaluator:
    """Runs the nightly evaluation and keeps the latest result."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize."""
        self.hass = hass
        self.entry = entry
        self.result: dict[str, Any] | None = None
        # Per day: savings achieved, possible and missed, for monthly totals.
        self.history: dict[str, dict[str, float]] = {}
        # Per day: forecast and actual heating energy.
        self.heating_history: dict[str, dict[str, float]] = {}
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self._listeners: list[Callable[[], None]] = []

    @property
    def heating_configured(self) -> bool:
        """Whether a heating forecast and the heating's meter are set."""
        config = self.config
        return bool(config.get(CONF_HEATING_FORECAST) and config.get(CONF_HEATING_USE))

    @property
    def config(self) -> dict[str, Any]:
        """Current settings: the options once they have been edited."""
        return dict(self.entry.options or self.entry.data)

    async def async_load(self) -> None:
        """Load the last stored result and the daily history."""
        stored = await self._store.async_load() or {}
        self.result = stored.get("result")
        self.history = stored.get("history") or {}
        self.heating_history = stored.get("heating_history") or {}
        if self.result:
            self._add_to_history(self.result)

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Call listener when a new result is available."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    async def async_evaluate(self, day: date) -> dict[str, Any]:
        """Evaluate a local calendar day and return the result."""
        result = await self._async_evaluate_use(day)
        if self.heating_configured:
            result["heating"] = await self._async_evaluate_heating(day)
        return result

    async def _async_evaluate_heating(self, day: date) -> dict[str, Any]:
        """How well the heating forecast matched the day's heating."""
        try:
            return await async_heating_day(
                self.hass,
                self.config[CONF_HEATING_FORECAST],
                self.config[CONF_HEATING_USE],
                day,
            )
        except EvaluationError as err:
            _LOGGER.warning("Cannot score the heating forecast for %s: %s", day, err)
            return {"status": "error", "reason": str(err)}

    async def _async_evaluate_use(self, day: date) -> dict[str, Any]:
        """Score how well the energy system was used on a day."""
        try:
            day_input, facts = await async_build_day(self.hass, self.config, day)
            outcome = await self.hass.async_add_executor_job(evaluate, day_input)
        except EvaluationError as err:
            _LOGGER.warning("Cannot evaluate %s: %s", day, err)
            return {"date": day.isoformat(), "status": "error", "reason": str(err)}
        result: dict[str, Any] = {
            "date": day.isoformat(),
            "status": "ok",
            "score": round(outcome.score, 1),
            "actual_cost": round(outcome.actual_cost, 2),
            "baseline_cost": round(outcome.baseline_cost, 2),
            "optimal_cost": round(outcome.optimal_cost, 2),
            "possible_savings": round(outcome.possible_savings, 2),
            "achieved_savings": round(outcome.achieved_savings, 2),
            "missed_savings": round(outcome.missed_savings, 2),
            "battery_start_value": round(outcome.start_value, 2),
            "battery_end_value": round(outcome.end_value_actual, 2),
            "optimal_battery_end_kwh": round(outcome.optimal_end_kwh, 2),
            "battery_wear_cost": round(outcome.battery_wear_actual, 2),
            "movable_loads": {
                entity_id: {
                    "actual_cost": round(outcome.movable_actual_cost[entity_id], 2),
                    "flat_cost": round(outcome.movable_flat_cost[entity_id], 2),
                }
                for entity_id in outcome.movable_actual_cost
            },
            **facts,
        }
        return result

    async def async_evaluate_yesterday(self, *_: Any) -> None:
        """Evaluate yesterday and publish the result."""
        yesterday = dt_util.now().date() - timedelta(days=1)
        await self.async_publish(await self.async_evaluate(yesterday))

    async def async_publish(self, result: dict[str, Any]) -> None:
        """Make a result the current one."""
        self.result = result
        await self.async_record(result)

    async def async_record(self, result: dict[str, Any]) -> None:
        """Keep a day's result for the monthly totals, and tell the sensors."""
        self._add_to_history(result)
        await self._store.async_save(
            {
                "result": self.result,
                "history": self.history,
                "heating_history": self.heating_history,
            }
        )
        for listener in list(self._listeners):
            listener()

    def _add_to_history(self, result: dict[str, Any]) -> None:
        heating = result.get("heating") or {}
        if heating.get("status") == "ok":
            self.heating_history[result["date"]] = {
                "forecast": heating["forecast_kwh"],
                "actual": heating["actual_kwh"],
            }
            for old in sorted(self.heating_history)[:-HISTORY_DAYS]:
                del self.heating_history[old]
        if result.get("status") != "ok":
            return
        self.history[result["date"]] = {
            "achieved": result["achieved_savings"],
            "possible": result["possible_savings"],
            "missed": result["missed_savings"],
        }
        for old in sorted(self.history)[:-HISTORY_DAYS]:
            del self.history[old]

    def month_summary(self) -> dict[str, Any] | None:
        """Totals for the month of the latest result.

        The score is the money saved over the money that could have been
        saved, so each day counts by how much it had to win.
        """
        if not self.result:
            return None
        month = self.result["date"][:7]
        days = [v for d, v in self.history.items() if d.startswith(month)]
        if not days:
            return {"month": month, "days": 0, "score": None}
        achieved = sum(d["achieved"] for d in days)
        possible = sum(d["possible"] for d in days)
        missed = sum(d["missed"] for d in days)
        if possible <= TOLERANCE:
            score = 100.0 if missed <= TOLERANCE else 0.0
        else:
            score = max(0.0, min(100.0, achieved / possible * 100))
        return {
            "month": month,
            "days": len(days),
            "score": round(score, 1),
            "achieved_savings": round(achieved, 2),
            "possible_savings": round(possible, 2),
            "missed_savings": round(missed, 2),
        }

    def heating_month_summary(self) -> dict[str, Any] | None:
        """Heating forecast totals for the month of the latest result."""
        if not self.result:
            return None
        month = self.result["date"][:7]
        days = [v for d, v in self.heating_history.items() if d.startswith(month)]
        accuracy = month_heating_accuracy(days)
        if accuracy is None:
            return {"month": month, "days": 0, "accuracy": None}
        forecast = sum(d["forecast"] for d in days)
        actual = sum(d["actual"] for d in days)
        return {
            "month": month,
            "days": len(days),
            "accuracy": round(accuracy, 1),
            "forecast_kwh": round(forecast, 2),
            "actual_kwh": round(actual, 2),
            "error_kwh": round(forecast - actual, 2),
            "missed_kwh": round(sum(abs(d["forecast"] - d["actual"]) for d in days), 2),
        }

    async def async_catch_up(self, *_: Any) -> None:
        """Evaluate yesterday if that was missed, e.g. after a restart."""
        yesterday = (dt_util.now().date() - timedelta(days=1)).isoformat()
        if self.result and self.result.get("date") == yesterday:
            return
        now = dt_util.now()
        if (now.hour, now.minute) < (RUN_HOUR, RUN_MINUTE):
            return  # the scheduled run will do it
        await self.async_evaluate_yesterday()


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the evaluate action."""

    async def handle_evaluate(call: ServiceCall) -> ServiceResponse:
        day: date = call.data.get(ATTR_DATE) or (
            dt_util.now().date() - timedelta(days=1)
        )
        if day >= dt_util.now().date():
            raise HomeAssistantError("Only days that have ended can be evaluated")
        entries = [
            entry
            for entry in hass.config_entries.async_entries(DOMAIN)
            if entry.state is ConfigEntryState.LOADED
        ]
        if not entries:
            raise HomeAssistantError("Evaluator is not set up")
        results = {}
        yesterday = dt_util.now().date() - timedelta(days=1)
        for entry in entries:
            evaluator: Evaluator = entry.runtime_data
            result = await evaluator.async_evaluate(day)
            if day == yesterday:
                await evaluator.async_publish(result)
            else:
                await evaluator.async_record(result)
            results[entry.title] = result
        return results

    hass.services.async_register(
        DOMAIN,
        SERVICE_EVALUATE,
        handle_evaluate,
        schema=vol.Schema({vol.Optional(ATTR_DATE): cv.date}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: EvaluatorConfigEntry) -> bool:
    """Set up Evaluator from a config entry."""
    evaluator = Evaluator(hass, entry)
    await evaluator.async_load()
    entry.runtime_data = evaluator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    entry.async_on_unload(
        async_track_time_change(
            hass,
            evaluator.async_evaluate_yesterday,
            hour=RUN_HOUR,
            minute=RUN_MINUTE,
            second=0,
        )
    )

    if hass.state is CoreState.running:
        # Added or reloaded while Home Assistant was already running: no boot
        # to wait for.
        entry.async_create_background_task(
            hass, evaluator.async_catch_up(), f"{DOMAIN} catch up"
        )
    else:

        @callback
        def schedule_catch_up(_: HomeAssistant) -> None:
            # At boot, wait until the system has settled before doing any work.
            entry.async_on_unload(
                async_call_later(hass, CATCH_UP_DELAY, evaluator.async_catch_up)
            )

        entry.async_on_unload(async_at_started(hass, schedule_catch_up))
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: EvaluatorConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
