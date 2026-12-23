"""Config flow: discovered via manufacturer id 2306, confirmed by the user."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_ADDRESS, CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import DOMAIN
from .protocol import MANUFACTURER_ID, device_type_name, parse_advertisement
from .regulation import (
    CONF_DEHUMIDIFIER,
    CONF_FAN,
    CONF_INSIDE_CO2,
    CONF_INSIDE_RH,
    CONF_INSIDE_RH_FALLBACK,
    CONF_INSIDE_TEMP,
    CONF_INSIDE_TEMP_FALLBACK,
    CONF_KIND,
    CONF_LIGHT,
    CONF_LIGHT_CONTROLLER,
    CONF_LIGHT_PORT,
    CONF_OUTSIDE_CO2,
    CONF_OUTSIDE_RH,
    CONF_OUTSIDE_TEMP,
    KIND_REGULATION,
)


def _sensor(device_class: str) -> selector.EntitySelector:
    return selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor", device_class=device_class))


def _regulation_schema(defaults: dict[str, Any], with_name: bool) -> vol.Schema:
    def opt(key: str) -> vol.Optional:
        return vol.Optional(key, description={"suggested_value": defaults.get(key)})

    def req(key: str) -> vol.Required:
        return vol.Required(key, description={"suggested_value": defaults.get(key)})

    fields: dict = {}
    if with_name:
        fields[vol.Required(CONF_NAME, default=defaults.get(CONF_NAME, ""))] = selector.TextSelector()
    fields.update({
        req(CONF_INSIDE_TEMP): _sensor("temperature"),
        req(CONF_INSIDE_RH): _sensor("humidity"),
        opt(CONF_INSIDE_TEMP_FALLBACK): _sensor("temperature"),
        opt(CONF_INSIDE_RH_FALLBACK): _sensor("humidity"),
        opt(CONF_OUTSIDE_TEMP): _sensor("temperature"),
        opt(CONF_OUTSIDE_RH): _sensor("humidity"),
        opt(CONF_INSIDE_CO2): _sensor("carbon_dioxide"),
        opt(CONF_OUTSIDE_CO2): _sensor("carbon_dioxide"),
        opt(CONF_LIGHT): selector.EntitySelector(
            selector.EntitySelectorConfig(domain=["sensor", "binary_sensor", "light", "switch"])
        ),
        req(CONF_FAN): selector.EntitySelector(selector.EntitySelectorConfig(domain="number")),
        opt(CONF_DEHUMIDIFIER): selector.EntitySelector(selector.EntitySelectorConfig(domain="switch")),
        opt(CONF_LIGHT_CONTROLLER): selector.ConfigEntrySelector(selector.ConfigEntrySelectorConfig(integration=DOMAIN)),
        opt(CONF_LIGHT_PORT): selector.NumberSelector(
            selector.NumberSelectorConfig(min=1, max=8, step=1, mode=selector.NumberSelectorMode.BOX)
        ),
    })
    return vol.Schema(fields)


def _title(info: BluetoothServiceInfoBleak) -> str | None:
    adv = parse_advertisement(info.manufacturer_data.get(MANUFACTURER_ID, b""))
    if adv is None:
        return None
    return f"AC Infinity {device_type_name(adv.device_type)} ({info.address[-5:]})"


class ACInfinityBLEConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovery: BluetoothServiceInfoBleak | None = None
        self._candidates: dict[str, str] = {}

    async def async_step_bluetooth(self, discovery_info: BluetoothServiceInfoBleak) -> ConfigFlowResult:
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        title = _title(discovery_info)
        if title is None:
            return self.async_abort(reason="not_supported")
        self._discovery = discovery_info
        self.context["title_placeholders"] = {"name": title}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self._discovery is not None
        title = _title(self._discovery) or self._discovery.address
        if user_input is not None:
            return self.async_create_entry(title=title, data={})
        self._set_confirm_only()
        return self.async_show_form(step_id="bluetooth_confirm", description_placeholders={"name": title})

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return RegulationOptionsFlow()

    @classmethod
    @callback
    def async_supports_options_flow(cls, config_entry: ConfigEntry) -> bool:
        return config_entry.data.get(CONF_KIND) == KIND_REGULATION

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="user", menu_options=["controller", "regulation"])

    async def async_step_regulation(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            await self.async_set_unique_id(f"regulation-{user_input[CONF_FAN]}")
            self._abort_if_unique_id_configured()
            name = user_input.pop(CONF_NAME)
            return self.async_create_entry(title=name, data={CONF_KIND: KIND_REGULATION, **user_input})
        return self.async_show_form(step_id="regulation", data_schema=_regulation_schema({}, with_name=True))

    async def async_step_controller(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title=self._candidates[address], data={})

        configured = self._async_current_ids(include_ignore=False)
        for info in async_discovered_service_info(self.hass, connectable=False):
            if info.address in configured or info.address in self._candidates:
                continue
            title = _title(info)
            if title:
                self._candidates[info.address] = title
        if not self._candidates:
            return self.async_abort(reason="no_devices_found")
        return self.async_show_form(
            step_id="controller",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): vol.In(self._candidates)}),
        )


class RegulationOptionsFlow(OptionsFlow):
    """Change the entities of a regulation."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        current = {**self.config_entry.data, **self.config_entry.options}
        return self.async_show_form(step_id="init", data_schema=_regulation_schema(current, with_name=False))
