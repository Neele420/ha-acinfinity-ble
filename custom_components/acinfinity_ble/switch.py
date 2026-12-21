"""Switch to keep the BLE connection open (needed for status sensors)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_OFF, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import ACInfinityConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ACInfinityConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    if entry.data.get("kind") == "regulation":
        from .regulation_entities import async_setup_switch

        await async_setup_switch(entry, async_add_entities)
        return
    async_add_entities([ACInfinityKeepConnectedSwitch(entry)])


class ACInfinityKeepConnectedSwitch(SwitchEntity, RestoreEntity):
    """On: Home Assistant keeps the connection open and receives status packets.

    Off: the connection is closed, so e.g. the AC Infinity app can connect.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "keep_connected"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False

    def __init__(self, entry: ACInfinityConfigEntry) -> None:
        self._connection = entry.runtime_data.connection
        address = entry.unique_id
        self._attr_unique_id = f"{address}-keep_connected"
        self._attr_device_info = DeviceInfo(connections={(CONNECTION_BLUETOOTH, address)})

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._connection.async_add_listener(self.async_write_ha_state))
        last = await self.async_get_last_state()
        # Default on; restore off if the user switched it off before.
        await self._connection.async_set_keep_connected(not (last and last.state == STATE_OFF))

    @property
    def is_on(self) -> bool:
        return self._connection.keep_connected

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"connected": self._connection.connected}

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._connection.async_set_keep_connected(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._connection.async_set_keep_connected(False)
