"""Passive sensors decoded from AC Infinity BLE advertisements."""

from __future__ import annotations

from homeassistant.components.bluetooth.passive_update_processor import (
    PassiveBluetoothDataProcessor,
    PassiveBluetoothDataUpdate,
    PassiveBluetoothEntityKey,
    PassiveBluetoothProcessorEntity,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import ACInfinityConfigEntry
from .const import MANUFACTURER
from .protocol import Advertisement, device_type_name

DESCRIPTIONS: dict[str, SensorEntityDescription] = {
    "temperature": SensorEntityDescription(
        key="temperature",
        translation_key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    "humidity": SensorEntityDescription(
        key="humidity",
        translation_key="humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    "raw": SensorEntityDescription(
        key="raw",
        translation_key="raw",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    "flags": SensorEntityDescription(
        key="flags",
        translation_key="flags",
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    "protocol_version": SensorEntityDescription(
        key="protocol_version",
        translation_key="protocol_version",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    "port_count": SensorEntityDescription(
        key="port_count",
        translation_key="port_count",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
}


def _to_update(adv: Advertisement | None) -> PassiveBluetoothDataUpdate:
    if adv is None:
        return PassiveBluetoothDataUpdate(devices={}, entity_descriptions={}, entity_data={}, entity_names={})
    values = {
        "temperature": adv.temperature,
        "humidity": adv.humidity,
        # MAC bytes (0-5) are left out so the state does not repeat the address.
        "raw": adv.raw[6:].hex(" "),
        "flags": adv.flags,
        "protocol_version": adv.protocol_version,
        "port_count": adv.port_count,
    }
    keys = {k: PassiveBluetoothEntityKey(k, None) for k in values}
    return PassiveBluetoothDataUpdate(
        devices={
            None: DeviceInfo(
                manufacturer=MANUFACTURER,
                model=device_type_name(adv.device_type),
                name=f"AC Infinity {device_type_name(adv.device_type).split(' (')[0]}",
            )
        },
        entity_descriptions={keys[k]: DESCRIPTIONS[k] for k in values},
        entity_data={keys[k]: v for k, v in values.items()},
        entity_names={},
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ACInfinityConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sensors."""
    coordinator = entry.runtime_data.coordinator
    processor = PassiveBluetoothDataProcessor(_to_update)
    entry.async_on_unload(
        processor.async_add_entities_listener(ACInfinitySensor, async_add_entities)
    )
    entry.async_on_unload(coordinator.async_register_processor(processor, SensorEntityDescription))


class ACInfinitySensor(
    PassiveBluetoothProcessorEntity[PassiveBluetoothDataProcessor[float | int | str | None, Advertisement | None]],
    SensorEntity,
):
    """A value from the advertisement."""

    @property
    def native_value(self) -> float | int | str | None:
        return self.processor.entity_data.get(self.entity_key)
