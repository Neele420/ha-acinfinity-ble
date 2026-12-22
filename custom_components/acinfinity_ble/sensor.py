"""Passive sensors decoded from AC Infinity BLE advertisements."""

from __future__ import annotations

import time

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
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfPressure, UnitOfRatio, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import ACInfinityConfigEntry
from .const import MANUFACTURER, STATUS_STALE_AFTER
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
    # Raw data changes with every packet: off by default, also in the diagnostics download.
    "raw": SensorEntityDescription(
        key="raw",
        translation_key="raw",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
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
    if entry.data.get("kind") == "regulation":
        from .regulation_entities import async_setup_sensor

        await async_setup_sensor(entry, async_add_entities)
        return
    coordinator = entry.runtime_data.coordinator
    processor = PassiveBluetoothDataProcessor(_to_update)
    entry.async_on_unload(
        processor.async_add_entities_listener(ACInfinitySensor, async_add_entities)
    )
    entry.async_on_unload(coordinator.async_register_processor(processor, SensorEntityDescription))
    async_add_entities(ACInfinityStatusSensor(entry, d) for d in STATUS_DESCRIPTIONS)


class ACInfinitySensor(
    PassiveBluetoothProcessorEntity[PassiveBluetoothDataProcessor[float | int | str | None, Advertisement | None]],
    SensorEntity,
):
    """A value from the advertisement."""

    @property
    def native_value(self) -> float | int | str | None:
        return self.processor.entity_data.get(self.entity_key)


# --- Sensors from the status packets of an open connection ------------------

STATUS_DESCRIPTIONS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="controller_temperature", translation_key="controller_temperature",
        device_class=SensorDeviceClass.TEMPERATURE, native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key="controller_humidity", translation_key="controller_humidity",
        device_class=SensorDeviceClass.HUMIDITY, native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key="controller_vpd", translation_key="controller_vpd",
        device_class=SensorDeviceClass.PRESSURE, native_unit_of_measurement=UnitOfPressure.KPA,
        state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
    ),
    SensorEntityDescription(
        key="probe_temperature", translation_key="probe_temperature",
        device_class=SensorDeviceClass.TEMPERATURE, native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key="probe_humidity", translation_key="probe_humidity",
        device_class=SensorDeviceClass.HUMIDITY, native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key="probe_vpd", translation_key="probe_vpd",
        device_class=SensorDeviceClass.PRESSURE, native_unit_of_measurement=UnitOfPressure.KPA,
        state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
    ),
    SensorEntityDescription(
        key="sensor_11", translation_key="sensor_11",
        device_class=SensorDeviceClass.CO2, native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="sensor_12", translation_key="sensor_12",
        native_unit_of_measurement=PERCENTAGE, state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key="status_raw", translation_key="status_raw", entity_category=EntityCategory.DIAGNOSTIC,
        # contains a counter that changes every second: off by default, also in the diagnostics download
        entity_registry_enabled_default=False,
    ),
)


class ACInfinityStatusSensor(SensorEntity):
    """A value from the status packets pushed over an open connection."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: ACInfinityConfigEntry, description: SensorEntityDescription) -> None:
        self.entity_description = description
        self._connection = entry.runtime_data.connection
        address = entry.unique_id
        self._attr_unique_id = f"{address}-status-{description.key}"
        self._attr_device_info = DeviceInfo(connections={(CONNECTION_BLUETOOTH, address)})

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._connection.async_add_listener(self.async_write_ha_state))

    @property
    def available(self) -> bool:
        c = self._connection
        return c.status_time > 0 and time.monotonic() - c.status_time < STATUS_STALE_AFTER

    @property
    def native_value(self) -> float | str | None:
        if self.entity_description.key == "status_raw":
            return self._connection.status_raw[:255] if self._connection.status_raw else None
        return self._connection.status.get(self.entity_description.key)
