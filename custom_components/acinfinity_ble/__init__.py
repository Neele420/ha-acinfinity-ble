"""AC Infinity BLE: local Bluetooth access to AC Infinity UIS controllers.

Version 0.1 is read-only: passive sensors from advertisements plus a
`read_port` action that sends a single read request over GATT.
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
)
from .protocol import DEFAULT_READ_IDS, Advertisement, MANUFACTURER_ID, parse_advertisement

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.SWITCH]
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




async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the read_port action."""

    async def _read_port(call: ServiceCall) -> ServiceResponse:
        entry = hass.config_entries.async_get_entry(call.data[ATTR_CONFIG_ENTRY])
        if entry is None or entry.domain != DOMAIN:
            raise ServiceValidationError("Unknown AC Infinity BLE config entry")
        if entry.state is not ConfigEntryState.LOADED:
            raise ServiceValidationError("AC Infinity BLE config entry is not loaded")
        data: ACInfinityData = entry.runtime_data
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
