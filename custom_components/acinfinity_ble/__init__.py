"""AC Infinity BLE: local Bluetooth access to AC Infinity UIS controllers.

Passive sensors from advertisements, status sensors over a kept connection,
a `read_port` action and, as the only write, `set_fan_speed`.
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
from .const import (
    ATTR_CONFIG_ENTRY,
    ATTR_IDS,
    ATTR_PORT,
    DOMAIN,
    EVENT_RESPONSE,
    SERVICE_READ_PORT,
    SERVICE_SET_FAN_SPEED,
    ATTR_SPEED,
)
from .protocol import DEFAULT_READ_IDS, Advertisement, MANUFACTURER_ID, parse_advertisement

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.NUMBER, Platform.SENSOR, Platform.SWITCH]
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




SET_FAN_SPEED_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_CONFIG_ENTRY): cv.string,
        vol.Required(ATTR_PORT): vol.All(vol.Coerce(int), vol.Range(min=1, max=16)),
        vol.Required(ATTR_SPEED): vol.All(vol.Coerce(int), vol.Range(min=0, max=10)),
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

    async def _read_port(call: ServiceCall) -> ServiceResponse:
        data = _get_data(hass, call.data[ATTR_CONFIG_ENTRY])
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
    """Set up a controller from a config entry."""
    address: str = entry.unique_id
    connection = ACInfinityConnection(hass, address)

    def _parse_service_info(service_info) -> Advertisement | None:
        data = service_info.manufacturer_data.get(MANUFACTURER_ID)
        adv = parse_advertisement(data) if data else None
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
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.connection.async_shutdown()
    return unloaded
