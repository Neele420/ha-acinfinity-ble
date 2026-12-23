"""AC Infinity BLE: local Bluetooth access to AC Infinity UIS controllers.

Passive sensors from advertisements, status sensors over a kept connection,
a `read_port` action and three verified writes: `set_fan_speed`,
`set_port_mode` (Off/On/Schedule) and `set_schedule` (schedule times).
"""

from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant.components.bluetooth import BluetoothScanningMode
from homeassistant.components.bluetooth.passive_update_processor import (
    PassiveBluetoothProcessorCoordinator,
)
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .connection import ACInfinityConnection
from .regulation import CONF_KIND, KIND_REGULATION, Regulator
from .const import (
    ATTR_CONFIG_ENTRY,
    ATTR_IDS,
    ATTR_PORT,
    DOMAIN,
    EVENT_RESPONSE,
    SERVICE_READ_PORT,
    SERVICE_SET_FAN_SPEED,
    SERVICE_SET_PORT_MODE,
    ATTR_MODE,
    ATTR_SPEED,
    ATTR_FORCE,
    ATTR_LIGHT_OFF,
    ATTR_LIGHT_ON,
    SERVICE_SET_SCHEDULE,
)
from .light_control import LightGuardError, now_minutes
from .light_logic import Target, switch_now_problem
from .protocol import WRITABLE_MODES, DEFAULT_READ_IDS, Advertisement, MANUFACTURER_ID, parse_advertisement

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.NUMBER, Platform.SENSOR, Platform.SWITCH]
REGULATION_PLATFORMS: list[Platform] = [
    Platform.BUTTON, Platform.NUMBER, Platform.SELECT, Platform.SENSOR, Platform.SWITCH, Platform.TIME,
]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


class ACInfinityData:
    """Runtime data of a config entry."""

    def __init__(self, coordinator: PassiveBluetoothProcessorCoordinator, connection: ACInfinityConnection) -> None:
        self.coordinator = coordinator
        self.connection = connection


type ACInfinityConfigEntry = ConfigEntry[ACInfinityData]

READ_PORT_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_CONFIG_ENTRY): cv.string,
        vol.Optional(ATTR_PORT, default=1): vol.All(vol.Coerce(int), vol.Range(min=0, max=16)),
        vol.Optional(ATTR_IDS, default=list(DEFAULT_READ_IDS)): vol.All(
            cv.ensure_list, [vol.All(vol.Coerce(int), vol.Range(min=0, max=0xFE))], vol.Length(min=1, max=32)
        ),
    }
)




SET_PORT_MODE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_CONFIG_ENTRY): cv.string,
        vol.Required(ATTR_PORT): vol.All(vol.Coerce(int), vol.Range(min=1, max=16)),
        vol.Required(ATTR_MODE): vol.In(list(WRITABLE_MODES)),
    }
)

SET_FAN_SPEED_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_CONFIG_ENTRY): cv.string,
        vol.Required(ATTR_PORT): vol.All(vol.Coerce(int), vol.Range(min=1, max=16)),
        vol.Required(ATTR_SPEED): vol.All(vol.Coerce(int), vol.Range(min=0, max=10)),
    }
)


SET_SCHEDULE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_CONFIG_ENTRY): cv.string,
        vol.Required(ATTR_PORT): vol.All(vol.Coerce(int), vol.Range(min=1, max=16)),
        vol.Required(ATTR_LIGHT_ON): cv.time,
        vol.Required(ATTR_LIGHT_OFF): cv.time,
        vol.Optional(ATTR_FORCE, default=False): cv.boolean,
    }
)


def _get_data(hass: HomeAssistant, entry_id: str) -> "ACInfinityData":
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN:
        raise ServiceValidationError("Unknown AC Infinity BLE config entry")
    if entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError("AC Infinity BLE config entry is not loaded")
    return entry.runtime_data


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions."""

    async def _set_fan_speed(call: ServiceCall) -> ServiceResponse:
        data = _get_data(hass, call.data[ATTR_CONFIG_ENTRY])
        if not isinstance(data, ACInfinityData):
            raise ServiceValidationError("This config entry is a regulation, not a controller")
        try:
            result = await data.connection.async_set_on_speed(call.data[ATTR_PORT], call.data[ATTR_SPEED])
        except Exception as err:  # noqa: BLE001 - report any BLE failure to the caller
            _LOGGER.warning("set_fan_speed failed: %s", err)
            raise HomeAssistantError(f"set_fan_speed failed: {err}") from err
        hass.bus.async_fire(EVENT_RESPONSE, result)
        if not result["success"]:
            raise HomeAssistantError(f"set_fan_speed did not take effect: {result}")
        return result

    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_FAN_SPEED,
        _set_fan_speed,
        schema=SET_FAN_SPEED_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def _set_port_mode(call: ServiceCall) -> ServiceResponse:
        data = _get_data(hass, call.data[ATTR_CONFIG_ENTRY])
        if not isinstance(data, ACInfinityData):
            raise ServiceValidationError("This config entry is a regulation, not a controller")
        try:
            result = await data.connection.async_set_port_mode(call.data[ATTR_PORT], WRITABLE_MODES[call.data[ATTR_MODE]])
        except Exception as err:  # noqa: BLE001 - report any BLE failure to the caller
            _LOGGER.warning("set_port_mode failed: %s", err)
            raise HomeAssistantError(f"set_port_mode failed: {err}") from err
        hass.bus.async_fire(EVENT_RESPONSE, result)
        if not result["success"]:
            raise HomeAssistantError(f"set_port_mode did not take effect: {result}")
        return result

    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_PORT_MODE,
        _set_port_mode,
        schema=SET_PORT_MODE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def _set_schedule(call: ServiceCall) -> ServiceResponse:
        data = _get_data(hass, call.data[ATTR_CONFIG_ENTRY])
        if not isinstance(data, ACInfinityData):
            raise ServiceValidationError("This config entry is a regulation, not a controller")
        port = call.data[ATTR_PORT]
        on = call.data[ATTR_LIGHT_ON].hour * 60 + call.data[ATTR_LIGHT_ON].minute
        off = call.data[ATTR_LIGHT_OFF].hour * 60 + call.data[ATTR_LIGHT_OFF].minute
        if on == off:
            raise ServiceValidationError("Licht an und Licht aus müssen verschieden sein")
        try:
            state = await data.connection.async_read_light(port)
            if state["mode"] == "schedule":
                current = Target("schedule", state["on"], state["off"]) if state["on"] is not None and state["off"] is not None else None
                problem = switch_now_problem(current, Target("schedule", on, off), now_minutes())
                if problem and not call.data[ATTR_FORCE]:
                    raise LightGuardError(f"Nicht übertragen: {problem}")
            result = await data.connection.async_set_schedule(port, on, off)
        except LightGuardError as err:
            raise ServiceValidationError(str(err)) from err
        except Exception as err:  # noqa: BLE001 - report any BLE failure to the caller
            _LOGGER.warning("set_schedule failed: %s", err)
            raise HomeAssistantError(f"set_schedule failed: {err}") from err
        hass.bus.async_fire(EVENT_RESPONSE, result)
        if not result["success"]:
            raise HomeAssistantError(f"set_schedule did not take effect: {result}")
        return result

    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_SCHEDULE,
        _set_schedule,
        schema=SET_SCHEDULE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def _read_port(call: ServiceCall) -> ServiceResponse:
        data = _get_data(hass, call.data[ATTR_CONFIG_ENTRY])
        if not isinstance(data, ACInfinityData):
            raise ServiceValidationError("This config entry is a regulation, not a controller")
        try:
            result = await data.connection.async_read(call.data[ATTR_PORT], call.data[ATTR_IDS])
        except Exception as err:  # noqa: BLE001 - report any BLE failure to the caller
            _LOGGER.warning("read_port failed: %s", err)
            raise HomeAssistantError(f"read_port failed: {err}") from err
        hass.bus.async_fire(EVENT_RESPONSE, result)
        return result

    hass.services.async_register(
        DOMAIN,
        SERVICE_READ_PORT,
        _read_port,
        schema=READ_PORT_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ACInfinityConfigEntry) -> bool:
    """Set up a controller or a regulation from a config entry."""
    if entry.data.get(CONF_KIND) == KIND_REGULATION:
        regulator = Regulator(hass, dict(entry.options) if entry.options else dict(entry.data))
        entry.runtime_data = regulator
        await hass.config_entries.async_forward_entry_setups(entry, REGULATION_PLATFORMS)
        regulator.async_start()
        entry.async_on_unload(regulator.async_stop)
        entry.async_on_unload(entry.add_update_listener(_async_reload))
        hass.async_create_task(regulator.async_run())
        return True

    address: str = entry.unique_id
    connection = ACInfinityConnection(hass, address)

    def _parse_service_info(service_info) -> Advertisement | None:
        data = service_info.manufacturer_data.get(MANUFACTURER_ID)
        adv = parse_advertisement(data) if data else None
        if adv is not None:
            # without the MAC bytes, for the diagnostics download
            connection.adv_raw = adv.raw[6:].hex(" ")
        if adv is not None and adv.port_count:
            connection.port_count = adv.port_count
        return adv

    coordinator = PassiveBluetoothProcessorCoordinator(
        hass,
        _LOGGER,
        address=address,
        mode=BluetoothScanningMode.PASSIVE,
        update_method=_parse_service_info,
    )
    entry.runtime_data = ACInfinityData(coordinator, connection)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Start only after the platforms registered their processors.
    entry.async_on_unload(coordinator.async_start())
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ACInfinityConfigEntry) -> bool:
    """Unload a config entry."""
    if entry.data.get(CONF_KIND) == KIND_REGULATION:
        return await hass.config_entries.async_unload_platforms(entry, REGULATION_PLATFORMS)
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.connection.async_shutdown()
    return unloaded


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
