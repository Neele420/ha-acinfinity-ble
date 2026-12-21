"""Fan speed of a port's On setting as a number entity (0-10).

One entity per port, disabled by default: enable only the ports that drive a
fan. Writing uses ACInfinityConnection.async_set_on_speed, which changes only
the speed nibble and verifies it by reading back. The value is read every
minute, but only while the connection is held ("keep connected" switch), so
the integration never opens extra connections in the background.
"""

from __future__ import annotations

from datetime import timedelta
import logging

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import ACInfinityConfigEntry
from .protocol import MAX_SPEED, PARAM_ON, find_block, on_byte_speed

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(seconds=60)
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ACInfinityConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    if entry.data.get("kind") == "regulation":
        from .regulation_entities import async_setup_number

        await async_setup_number(entry, async_add_entities)
        return
    ports = entry.runtime_data.connection.port_count or 8
    async_add_entities(ACInfinityFanSpeed(entry, port) for port in range(1, ports + 1))


class ACInfinityFanSpeed(NumberEntity):
    """Speed 0-10 of the On setting of one port."""

    _attr_has_entity_name = True
    _attr_translation_key = "fan_speed"
    _attr_native_min_value = 0
    _attr_native_max_value = MAX_SPEED
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER
    _attr_entity_registry_enabled_default = False
    _attr_should_poll = True

    def __init__(self, entry: ACInfinityConfigEntry, port: int) -> None:
        self._connection = entry.runtime_data.connection
        self._port = port
        address = entry.unique_id
        self._attr_unique_id = f"{address}-port{port}-fan_speed"
        self._attr_translation_placeholders = {"port": str(port)}
        self._attr_device_info = DeviceInfo(connections={(CONNECTION_BLUETOOTH, address)})
        self._attr_native_value = None
        self._last_available = False
        self._refresh_pending = False

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._connection.async_add_listener(self._connection_changed))
        self._connection_changed()

    def _connection_changed(self) -> None:
        # read right away once connected instead of waiting for the next poll
        if self._connection.connected and self._attr_native_value is None and not self._refresh_pending:
            self._refresh_pending = True
            self.async_schedule_update_ha_state(True)
        # write state only when availability flips, not on every status packet
        if self.available != self._last_available:
            self._last_available = self.available
            self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return self._connection.connected and self._attr_native_value is not None

    async def async_update(self) -> None:
        self._refresh_pending = False
        if not self._connection.connected:
            return
        try:
            result = await self._connection.async_read(self._port, [PARAM_ON])
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Reading port %s speed failed: %s", self._port, err)
            return
        block = find_block(result.get("blocks", []), PARAM_ON)
        if block and len(block) == 1 and result.get("body_crc_ok"):
            self._attr_native_value = on_byte_speed(block[0])
        self._last_available = self.available

    async def async_set_native_value(self, value: float) -> None:
        speed = int(round(value))
        try:
            result = await self._connection.async_set_on_speed(self._port, speed)
        except Exception as err:  # noqa: BLE001
            raise HomeAssistantError(f"Setting port {self._port} to speed {speed} failed: {err}") from err
        if result.get("speed_after") is not None:
            self._attr_native_value = result["speed_after"]
        self.async_write_ha_state()
        if not result["success"]:
            raise HomeAssistantError(f"Port {self._port} did not take speed {speed}: {result}")
