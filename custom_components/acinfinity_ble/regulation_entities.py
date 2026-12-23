"""Entities of a regulation config entry: switch, phase select, settings, sensors."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.number import NumberEntityDescription, NumberMode, RestoreNumber
from homeassistant.components.select import SelectEntity
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    STATE_ON,
    EntityCategory,
    UnitOfPressure,
    UnitOfRatio,
    UnitOfTemperature,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .climate_logic import PHASES
from .const import DOMAIN
from .regulation import Regulator


class RegulationEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, key: str) -> None:
        self._regulator: Regulator = entry.runtime_data
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}-{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="AC Infinity BLE",
            model="Klimaregelung",
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._regulator.async_add_listener(self.async_write_ha_state))


# --- switch --------------------------------------------------------------


class RegulationSwitch(RegulationEntity, SwitchEntity, RestoreEntity):
    """Regulation on/off. Off by default: then it only shows what it would do."""

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "regulation")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        self._regulator.enabled = bool(last and last.state == STATE_ON)

    @property
    def is_on(self) -> bool:
        return self._regulator.enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._regulator.async_set_enabled(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._regulator.async_set_enabled(False)


class EnergySavingSwitch(RegulationEntity, SwitchEntity, RestoreEntity):
    """On (default): the exhaust goes first, the dehumidifier only when needed."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "energy_saving")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        self._regulator.energy_saving = not (last and last.state == "off")

    @property
    def is_on(self) -> bool:
        return self._regulator.energy_saving

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._regulator.async_set_energy_saving(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._regulator.async_set_energy_saving(False)


class DewProtectionSwitch(RegulationEntity, SwitchEntity, RestoreEntity):
    """On (default): keep the dew point away from the coldest expected temperature."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "dew_protection")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        self._regulator.dew_protection = not (last and last.state == "off")

    @property
    def is_on(self) -> bool:
        return self._regulator.dew_protection

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._regulator.async_set_flag("dew_protection", True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._regulator.async_set_flag("dew_protection", False)


class DewPointSensor(RegulationEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "dew_point")

    @property
    def native_value(self) -> float | None:
        d = self._regulator.decision
        return d.details.get("dew_point") if d else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        d = self._regulator.decision
        return {"limit": d.details.get("dew_limit")} if d else {}


async def async_setup_switch(entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([RegulationSwitch(entry), EnergySavingSwitch(entry), DewProtectionSwitch(entry)])


# --- phase select ----------------------------------------------------------


class PhaseSelect(RegulationEntity, SelectEntity, RestoreEntity):
    """Choosing a phase loads its default limits into the setting numbers."""

    _attr_options = list(PHASES)

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "phase")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state in PHASES:
            # keep the restored numbers, do not reload defaults
            self._regulator.set_phase(last.state, load_defaults=False)

    @property
    def current_option(self) -> str:
        return self._regulator.phase

    async def async_select_option(self, option: str) -> None:
        self._regulator.set_phase(option, load_defaults=True)
        await self._regulator.async_run()


async def async_setup_select(entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([PhaseSelect(entry)])


# --- setting numbers -------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class SettingDescription(NumberEntityDescription):
    pass


SETTINGS: tuple[SettingDescription, ...] = (
    SettingDescription(key="vpd_target", native_min_value=0.3, native_max_value=2.0, native_step=0.05,
                       native_unit_of_measurement=UnitOfPressure.KPA),
    SettingDescription(key="rh_max", native_min_value=30, native_max_value=95, native_step=1,
                       native_unit_of_measurement=PERCENTAGE),
    SettingDescription(key="temp_max", native_min_value=15, native_max_value=35, native_step=0.5,
                       native_unit_of_measurement=UnitOfTemperature.CELSIUS),
    SettingDescription(key="temp_min_day", native_min_value=10, native_max_value=30, native_step=0.5,
                       native_unit_of_measurement=UnitOfTemperature.CELSIUS),
    SettingDescription(key="temp_min_night", native_min_value=10, native_max_value=30, native_step=0.5,
                       native_unit_of_measurement=UnitOfTemperature.CELSIUS),
    SettingDescription(key="fan_min", native_min_value=0, native_max_value=10, native_step=1),
    SettingDescription(key="fan_max", native_min_value=0, native_max_value=10, native_step=1),
    SettingDescription(key="fan_min_night", native_min_value=0, native_max_value=10, native_step=1),
    SettingDescription(key="co2_min", native_min_value=300, native_max_value=1500, native_step=50,
                       native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION),
    SettingDescription(key="leaf_offset", native_min_value=0, native_max_value=5, native_step=0.1,
                       native_unit_of_measurement=UnitOfTemperature.CELSIUS),
)


class SettingNumber(RegulationEntity, RestoreNumber):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX

    def __init__(self, entry: ConfigEntry, description: SettingDescription) -> None:
        super().__init__(entry, description.key)
        self.entity_description = description

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            self._regulator.values[self.entity_description.key] = last.native_value

    @property
    def native_value(self) -> float:
        return self._regulator.values[self.entity_description.key]

    async def async_set_native_value(self, value: float) -> None:
        key = self.entity_description.key
        values = self._regulator.values
        if key == "fan_min" and value > values["fan_max"]:
            raise ServiceValidationError(f"Abluft Minimum ({value:g}) darf nicht über dem Maximum ({values['fan_max']:g}) liegen")
        if key == "fan_max" and value < values["fan_min"]:
            raise ServiceValidationError(f"Abluft Maximum ({value:g}) darf nicht unter dem Minimum ({values['fan_min']:g}) liegen")
        if key == "fan_min_night" and value > values["fan_max"]:
            raise ServiceValidationError(f"Abluft Minimum Nacht ({value:g}) darf nicht über dem Maximum ({values['fan_max']:g}) liegen")
        self._regulator.set_value(key, value)
        await self._regulator.async_run()


async def async_setup_number(entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities(SettingNumber(entry, d) for d in SETTINGS)


# --- sensors -----------------------------------------------------------------


class LeafVpdSensor(RegulationEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.PRESSURE
    _attr_native_unit_of_measurement = UnitOfPressure.KPA
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "leaf_vpd")

    @property
    def native_value(self) -> float | None:
        return self._regulator.leaf_vpd


class ReasonSensor(RegulationEntity, SensorEntity):
    """What the regulation does (or would do while switched off) and why."""

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "reason")

    @property
    def native_value(self) -> str | None:
        d = self._regulator.decision
        if d is None:
            return None
        text = d.reason if self._regulator.enabled else f"Vorschau: {d.reason}"
        return text[:255]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        d = self._regulator.decision
        if d is None:
            return {}
        return {
            **d.details,
            "fan_target": d.fan_speed,
            "dehumidifier_target": d.dehumidifier_on,
            "full_reason": d.reason,
            "last_error": self._regulator.last_error,
        }


async def async_setup_sensor(entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([LeafVpdSensor(entry), ReasonSensor(entry), DewPointSensor(entry)])
