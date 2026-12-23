"""Climate regulation for one controlled space (one config entry of kind "regulation").

Works with any Home Assistant entities: the inside/outside sensors, a number
entity for the exhaust speed and an optional switch for a dehumidifier.
While the regulation switch is off it still computes what it would do
(preview), but changes nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
import logging
import time
from typing import Any

from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval

from .climate_logic import DEFAULT_PHASE, PHASES, Decision, Readings, Settings, decide, leaf_vpd

_LOGGER = logging.getLogger(__name__)

INTERVAL = timedelta(seconds=60)
FAN_STEP_INTERVAL = 120  # s between fan changes
DEHUMIDIFIER_MIN_SWITCH = 120  # s between switch commands; run times are in climate_logic

CONF_KIND = "kind"
KIND_REGULATION = "regulation"
CONF_INSIDE_TEMP = "inside_temperature"
CONF_INSIDE_RH = "inside_humidity"
CONF_INSIDE_TEMP_FALLBACK = "inside_temperature_fallback"
CONF_INSIDE_RH_FALLBACK = "inside_humidity_fallback"
CONF_OUTSIDE_TEMP = "outside_temperature"
CONF_OUTSIDE_RH = "outside_humidity"
CONF_INSIDE_CO2 = "inside_co2"
CONF_OUTSIDE_CO2 = "outside_co2"
CONF_LIGHT = "light"
CONF_FAN = "fan"
CONF_DEHUMIDIFIER = "dehumidifier"

# settings that every phase sets; the rest is independent of the phase
PHASE_KEYS = ("vpd_target", "rh_max", "temp_max", "temp_min_day", "temp_min_night")
GENERAL_DEFAULTS = {"fan_min": 0, "fan_max": 8, "fan_min_night": 0, "co2_min": 600, "leaf_offset": 1.5}


class Regulator:
    """Runs decide() every minute and applies the result while enabled."""

    def __init__(self, hass: HomeAssistant, config: dict[str, Any]) -> None:
        self.hass = hass
        self.config = config
        self.enabled = False
        self.energy_saving = True
        self.dew_protection = True
        self._fan_at_max_since: float | None = None
        self._dehum_state: bool | None = None
        self._dehum_since: float | None = None  # wall clock
        self._missing_since: float | None = None  # monotonic
        self._emergency_logged = False
        self.phase = DEFAULT_PHASE
        self.values: dict[str, float] = {**PHASES[DEFAULT_PHASE], **GENERAL_DEFAULTS}
        self.decision: Decision | None = None
        self.leaf_vpd: float | None = None
        self.last_error: str | None = None
        self._last_fan_change = 0.0
        self._last_dehumidifier_change = 0.0
        self._listeners: list[Callable[[], None]] = []
        self._unsub: Callable[[], None] | None = None

    # -- lifecycle ---------------------------------------------------------
    @callback
    def async_start(self) -> None:
        self._unsub = async_track_time_interval(self.hass, self._async_tick, INTERVAL)

    @callback
    def async_stop(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    @callback
    def async_add_listener(self, update: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(update)

        @callback
        def _remove() -> None:
            self._listeners.remove(update)

        return _remove

    @callback
    def _notify(self) -> None:
        for update in list(self._listeners):
            update()

    # -- settings ----------------------------------------------------------
    @callback
    def set_phase(self, phase: str, load_defaults: bool = True) -> None:
        self.phase = phase
        if load_defaults:
            self.values.update(PHASES[phase])
        self._notify()

    @callback
    def set_value(self, key: str, value: float) -> None:
        self.values[key] = value
        self._notify()

    async def async_set_flag(self, name: str, value: bool) -> None:
        setattr(self, name, value)
        await self.async_run()

    async def async_set_energy_saving(self, saving: bool) -> None:
        self.energy_saving = saving
        await self.async_run()

    async def async_set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        if enabled:
            # allow an immediate first step
            self._last_fan_change = 0.0
        await self.async_run()

    # -- inputs ------------------------------------------------------------
    def _number(self, key: str) -> float | None:
        entity_id = self.config.get(key)
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None:
            return None
        try:
            return float(state.state)
        except ValueError:
            return None

    def _light_on(self) -> bool | None:
        entity_id = self.config.get(CONF_LIGHT)
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None or state.state in ("unknown", "unavailable"):
            return None
        try:
            return float(state.state) > 0
        except ValueError:
            return state.state == STATE_ON

    def _switch_on(self, key: str) -> bool | None:
        entity_id = self.config.get(key)
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None or state.state in ("unknown", "unavailable"):
            return None
        return state.state == STATE_ON

    def readings(self) -> tuple[Readings, list[str]]:
        notes: list[str] = []
        temp = self._number(CONF_INSIDE_TEMP)
        rh = self._number(CONF_INSIDE_RH)
        if temp is None or rh is None:
            fb_temp = self._number(CONF_INSIDE_TEMP_FALLBACK)
            fb_rh = self._number(CONF_INSIDE_RH_FALLBACK)
            if fb_temp is not None and fb_rh is not None:
                temp, rh = fb_temp, fb_rh
                notes.append("Ersatzsensor")
        fan = self._number(CONF_FAN)
        now = time.monotonic()
        if temp is None or rh is None:
            if self._missing_since is None:
                self._missing_since = now
            missing = now - self._missing_since
        else:
            self._missing_since = None
            missing = 0.0
        dehum = self._switch_on(CONF_DEHUMIDIFIER)
        if dehum is not None and dehum != self._dehum_state:
            # a real change (unavailable in between does not count)
            state = self.hass.states.get(self.config[CONF_DEHUMIDIFIER])
            self._dehum_state = dehum
            self._dehum_since = state.last_changed.timestamp() if state is not None else time.time()
        dehum_secs = time.time() - self._dehum_since if self._dehum_since is not None else None
        if fan is not None and fan >= self.values["fan_max"]:
            if self._fan_at_max_since is None:
                self._fan_at_max_since = now
        else:
            self._fan_at_max_since = None
        at_max = now - self._fan_at_max_since if self._fan_at_max_since is not None else 0.0
        return (
            Readings(
                inside_temp=temp,
                inside_rh=rh,
                outside_temp=self._number(CONF_OUTSIDE_TEMP),
                outside_rh=self._number(CONF_OUTSIDE_RH),
                inside_co2=self._number(CONF_INSIDE_CO2),
                outside_co2=self._number(CONF_OUTSIDE_CO2),
                light_on=self._light_on(),
                fan_speed=int(round(fan)) if fan is not None else None,
                dehumidifier_on=dehum,
                fan_at_max_seconds=at_max,
                dehumidifier_seconds=dehum_secs,
                missing_seconds=missing,
            ),
            notes,
        )

    def settings(self) -> Settings:
        v = self.values
        return Settings(
            vpd_target=v["vpd_target"],
            rh_max=v["rh_max"],
            temp_max=v["temp_max"],
            temp_min_day=v["temp_min_day"],
            temp_min_night=v["temp_min_night"],
            fan_min=int(v["fan_min"]),
            fan_max=int(v["fan_max"]),
            fan_min_night=int(v.get("fan_min_night", 0)),
            co2_min=v["co2_min"],
            leaf_offset=v["leaf_offset"],
            energy_saving=self.energy_saving,
            dew_protection=self.dew_protection,
        )

    # -- cycle -------------------------------------------------------------
    async def _async_tick(self, _now: Any = None) -> None:
        await self.async_run()

    async def async_run(self) -> None:
        readings, notes = self.readings()
        settings = self.settings()
        decision = decide(readings, settings)
        emergency = bool(decision.details.get("emergency_mode"))
        if emergency != self._emergency_logged:
            self._emergency_logged = emergency
            if emergency:
                _LOGGER.warning("Emergency mode, no inside values: %s", decision.reason)
            else:
                _LOGGER.info("Emergency mode ended, inside values are back")
        if readings.inside_temp is not None and readings.inside_rh is not None:
            self.leaf_vpd = round(leaf_vpd(readings.inside_temp, readings.inside_rh, settings.leaf_offset), 2)
        else:
            self.leaf_vpd = None
        if notes:
            decision.reason += " (" + ", ".join(notes) + ")"
        decision.details["readings"] = readings.__dict__
        self.decision = decision
        self.last_error = None

        if self.enabled:
            await self._apply(decision)
        self._notify()

    async def _apply(self, decision: Decision) -> None:
        now = time.monotonic()
        if decision.fan_speed is not None and now - self._last_fan_change >= FAN_STEP_INTERVAL:
            try:
                await self.hass.services.async_call(
                    "number", "set_value",
                    {"entity_id": self.config[CONF_FAN], "value": decision.fan_speed},
                    blocking=True,
                )
                self._last_fan_change = now
            except Exception as err:  # noqa: BLE001
                self.last_error = f"Abluft: {err}"
                _LOGGER.warning("Setting %s failed: %s", self.config[CONF_FAN], err)
        if (
            decision.dehumidifier_on is not None
            and self.config.get(CONF_DEHUMIDIFIER)
            and now - self._last_dehumidifier_change >= DEHUMIDIFIER_MIN_SWITCH
        ):
            try:
                await self.hass.services.async_call(
                    "switch", "turn_on" if decision.dehumidifier_on else "turn_off",
                    {"entity_id": self.config[CONF_DEHUMIDIFIER]},
                    blocking=True,
                )
                self._last_dehumidifier_change = now
            except Exception as err:  # noqa: BLE001
                self.last_error = f"Entfeuchter: {err}"
                _LOGGER.warning("Switching %s failed: %s", self.config[CONF_DEHUMIDIFIER], err)
