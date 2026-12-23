"""Climate regulation for one controlled space (one config entry of kind "regulation").

Works with any Home Assistant entities: the inside/outside sensors, a number
entity for the exhaust speed and an optional switch for a dehumidifier.
While the regulation switch is off it still computes what it would do
(preview), but changes nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
import logging
import time
from typing import Any

from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval

from homeassistant.util import dt as dt_util

from .climate_logic import DEFAULT_PHASE, PHASES, Decision, Readings, Settings, decide, leaf_vpd
from . import light_logic as ll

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
CONF_LIGHT_CONTROLLER = "light_controller"  # config entry id of the controller with the LED
CONF_LIGHT_PORT = "light_port"
LIGHT_READ_INTERVAL = 600  # s between schedule reads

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
        # light control (only with a light controller configured)
        self.light_program = "12_12"
        self.light_on = 13 * 60
        self.light_off = 1 * 60
        self.autoflower = False
        self.shift_active = False
        self.shift_target = 22 * 60
        self.shift_step = 30
        self.light_state: dict[str, Any] | None = None
        self.led_level_now: int | None = None
        self._unsub_ports = None
        self._ports_connection = None
        self.light_error: str | None = None
        self.light_last_result: str | None = None
        self.suggestion: int | None = None
        self.suggestion_info: dict[str, Any] = {}
        self._suggestion_day: date | None = None
        self._last_light_read = 0.0
        self._last_shift_day: date | None = None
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
        if self._unsub_ports is not None:
            try:
                self._unsub_ports()
            except ValueError:
                pass
            self._unsub_ports = None
            self._ports_connection = None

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
            drying=self.phase == "drying",
        )

    # -- cycle -------------------------------------------------------------
    async def _async_tick(self, _now: Any = None) -> None:
        await self.async_run()
        if self.light_configured:
            await self._async_light_tick()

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

    # -- light ---------------------------------------------------------------
    @property
    def light_configured(self) -> bool:
        return bool(self.config.get(CONF_LIGHT_CONTROLLER) and self.config.get(CONF_LIGHT_PORT))

    def _light_connection(self):
        entry = self.hass.config_entries.async_get_entry(self.config.get(CONF_LIGHT_CONTROLLER) or "")
        if entry is None or not hasattr(entry, "runtime_data") or not hasattr(entry.runtime_data, "connection"):
            return None
        return entry.runtime_data.connection

    @property
    def light_port(self) -> int:
        return int(self.config.get(CONF_LIGHT_PORT) or 1)

    def light_target(self) -> ll.Target:
        return ll.target_for(self.light_program, self.light_on, self.light_off)

    @property
    def recommended_program(self) -> str:
        return ll.recommended_program(self.phase, self.autoflower)

    async def async_read_light(self) -> None:
        connection = self._light_connection()
        if connection is None:
            self.light_error = "Controller nicht geladen"
            return
        try:
            self.light_state = await connection.async_read_light(self.light_port)
            self.light_error = None
        except Exception as err:  # noqa: BLE001
            self.light_error = f"Lesen fehlgeschlagen: {err}"
        self._last_light_read = time.monotonic()
        self._notify()

    def _ports_read(self) -> None:
        connection = self._light_connection()
        level = connection.ports.get(self.light_port, {}).get("level") if connection else None
        if level != self.led_level_now:
            self.led_level_now = level
            self._notify()

    async def async_set_led_level(self, level: int) -> None:
        """Set the LED maximum level (Schedule and 24/0 alike), verified by reading back."""
        connection = self._light_connection()
        if connection is None:
            raise RuntimeError("Der Controller mit der LED ist nicht geladen")
        result = await connection.async_set_led_level(self.light_port, level)
        if not result.get("success"):
            raise RuntimeError(f"LED-Höchststufe nicht bestätigt: {result}")
        self.light_last_result = f"{dt_util.now():%d.%m. %H:%M}: LED-Höchststufe {level} übertragen"
        await self.async_read_light()

    async def async_apply_light(self, force: bool = False) -> None:
        """Write program and times to the controller (button)."""
        from .light_control import async_apply

        connection = self._light_connection()
        if connection is None:
            raise RuntimeError("Der Controller mit der LED ist nicht geladen")
        result = await async_apply(connection, self.light_port, self.light_target(), force)
        self.light_state = result["after"]
        self.light_last_result = f"{dt_util.now():%d.%m. %H:%M}: {result['target']} übertragen"
        self._notify()

    async def _async_light_tick(self) -> None:
        connection = self._light_connection()
        if connection is None:
            return
        if connection.connected and time.monotonic() - self._last_light_read >= LIGHT_READ_INTERVAL:
            await self.async_read_light()
        if connection is not self._ports_connection:
            # first tick, or the controller entry was reloaded (new connection object)
            if self._unsub_ports is not None:
                try:
                    self._unsub_ports()
                except ValueError:
                    pass
            self._ports_connection = connection
            self._unsub_ports = connection.async_add_ports_listener(self._ports_read)
        if connection.connected:
            try:
                await connection.async_read_ports()
            except Exception:  # noqa: BLE001
                if self.led_level_now is not None:
                    self.led_level_now = None
                    self._notify()
        today = dt_util.now().date()
        if self._suggestion_day != today:
            self._suggestion_day = today
            self.hass.async_create_task(self._async_update_suggestion())
        await self._async_shift_step(today)

    async def _async_shift_step(self, today: date) -> None:
        """One step per day, written during the light phase."""
        state = self.light_state
        if not self.shift_active or self._last_shift_day == today or not state or state.get("mode") != "schedule":
            return
        on, off = state.get("on"), state.get("off")
        if on is None or off is None:
            return
        now = dt_util.now().hour * 60 + dt_util.now().minute
        since_on = (now - on) % ll.DAY
        if not ll.SHIFT_DELAY <= since_on < ll.SHIFT_DELAY + 30 or since_on >= ll.light_minutes(on, off):
            return
        self._last_shift_day = today
        step = ll.shift_step(on, off, self.shift_target, self.shift_step)
        if step is None:
            self.shift_active = False
            self.light_last_result = f"{dt_util.now():%d.%m. %H:%M}: Verschiebung fertig, Licht an {ll.fmt(on)}"
            self._notify()
            return
        from .light_control import async_apply

        try:
            result = await async_apply(self._light_connection(), self.light_port, ll.Target("schedule", *step))
        except Exception as err:  # noqa: BLE001
            self.light_error = f"Verschieben fehlgeschlagen: {err}"
            _LOGGER.warning("Light shift failed: %s", err)
            self._notify()
            return
        self.light_state = result["after"]
        self.light_on = step[0]
        if self.light_program == "custom":
            self.light_off = step[1]
        if step[0] == self.shift_target:
            self.shift_active = False
        self.light_last_result = f"{dt_util.now():%d.%m. %H:%M}: verschoben auf {ll.fmt(step[0])}–{ll.fmt(step[1])}"
        self._notify()

    async def _async_update_suggestion(self) -> None:
        """Coolest light window from the outside (room) temperature of the last 7 days."""
        sensor = self.config.get(CONF_OUTSIDE_TEMP)
        hours = ll.LIGHT_HOURS.get(self.light_program) or ll.light_minutes(self.light_on, self.light_off) // 60
        if not sensor or not hours:
            self.suggestion, self.suggestion_info = None, {"reason": "kein Raumsensor oder keine Lichtdauer"}
            return
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import statistics_during_period

            start = dt_util.utcnow() - timedelta(days=7)
            stats = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period, self.hass, start, None, {sensor}, "hour", None, {"mean"}
            )
        except Exception as err:  # noqa: BLE001
            self.suggestion, self.suggestion_info = None, {"reason": f"keine Statistik: {err}"}
            return
        buckets: dict[int, list[float]] = {}
        for row in stats.get(sensor, []):
            if row.get("mean") is None:
                continue
            start_ts = row["start"]
            hour = dt_util.as_local(dt_util.utc_from_timestamp(start_ts if start_ts < 1e11 else start_ts / 1000)).hour
            buckets.setdefault(hour, []).append(row["mean"])
        means = {h: sum(v) / len(v) for h, v in buckets.items()}
        self.suggestion, self.suggestion_info = ll.coolest_start(means, hours)
        self.suggestion_info["light_hours"] = hours
        self._notify()
