"""Config flow for HF BLE Light integration."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    CONF_ADAPTER_MAC,
    CONF_DEVICE_ID,
    CONF_ESPHOME_SERVICE,
    CONF_GROUP_INDEX,
    CONF_MAX_KELVIN,
    CONF_MIN_BRIGHTNESS_PCT,
    CONF_MIN_KELVIN,
    CONF_PROTOCOL_MODE,
    CONF_REPEATS,
    CONF_STEP_DURATION_MS,
    CONF_TRANSPORT_MODE,
    DEFAULT_ESPHOME_SERVICE,
    DEFAULT_GROUP_INDEX,
    DEFAULT_MAX_KELVIN,
    DEFAULT_MIN_BRIGHTNESS_PCT,
    DEFAULT_MIN_KELVIN,
    DEFAULT_PROTOCOL_MODE,
    DEFAULT_REPEATS,
    DEFAULT_STEP_DURATION_MS,
    DEFAULT_TRANSPORT_MODE,
    DOMAIN,
    PROTOCOL_MODES,
    TRANSPORT_MODES,
)
from .protocol import generate_random_device_id
from .transmitter import async_discover_adapters


def _build_adapter_selector(adapters_macs: list[tuple[str, str]]) -> SelectSelector:
    options = [SelectOptionDict(value=mac, label=label) for mac, label in adapters_macs]
    if not options:
        options.append(SelectOptionDict(value="AUTO", label="AUTO (첫 번째 로컬 어댑터)"))
    return SelectSelector(
        SelectSelectorConfig(
            options=options,
            mode=SelectSelectorMode.DROPDOWN,
            custom_value=True,
        )
    )


def _protocol_selector() -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=[SelectOptionDict(value=mode, label=mode) for mode in PROTOCOL_MODES],
            mode=SelectSelectorMode.DROPDOWN,
            translation_key="protocol_mode",
        )
    )


def _transport_selector() -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=[SelectOptionDict(value=mode, label=mode) for mode in TRANSPORT_MODES],
            mode=SelectSelectorMode.DROPDOWN,
            translation_key="transport_mode",
        )
    )


class HfBleLightConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for HF BLE Light."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Handle the initial step."""
        if user_input is not None:
            adapter_mac = str(user_input[CONF_ADAPTER_MAC]).strip().upper()
            device_id = int(user_input[CONF_DEVICE_ID])
            group_index = int(user_input[CONF_GROUP_INDEX])

            unique_id = f"{adapter_mac}_{device_id}_{group_index}"
            await self.async_set_unique_id(unique_id)
            self._abort_if_unique_id_configured()

            data = {
                CONF_ADAPTER_MAC: adapter_mac,
                CONF_ESPHOME_SERVICE: str(user_input.get(CONF_ESPHOME_SERVICE, DEFAULT_ESPHOME_SERVICE)).strip(),
                CONF_DEVICE_ID: device_id,
                CONF_GROUP_INDEX: group_index,
                CONF_PROTOCOL_MODE: user_input[CONF_PROTOCOL_MODE],
                CONF_TRANSPORT_MODE: user_input[CONF_TRANSPORT_MODE],
            }
            return self.async_create_entry(title=user_input[CONF_NAME], data=data)

        discovered = await async_discover_adapters()
        adapter_choices = [(info.mac, info.label) for info in discovered]
        default_adapter = adapter_choices[0][0] if adapter_choices else "AUTO"

        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default="HF BLE Light"): str,
                vol.Required(CONF_ADAPTER_MAC, default=default_adapter): _build_adapter_selector(adapter_choices),
                vol.Required(CONF_DEVICE_ID, default=generate_random_device_id()): NumberSelector(
                    NumberSelectorConfig(min=1, max=0xFFFFFFFF, step=1, mode=NumberSelectorMode.BOX)
                ),
                vol.Required(CONF_GROUP_INDEX, default=DEFAULT_GROUP_INDEX): NumberSelector(
                    NumberSelectorConfig(min=1, max=15, step=1, mode=NumberSelectorMode.BOX)
                ),
                vol.Required(CONF_PROTOCOL_MODE, default=DEFAULT_PROTOCOL_MODE): _protocol_selector(),
                vol.Required(CONF_TRANSPORT_MODE, default=DEFAULT_TRANSPORT_MODE): _transport_selector(),
                vol.Optional(CONF_ESPHOME_SERVICE, default=DEFAULT_ESPHOME_SERVICE): str,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> HfBleLightOptionsFlow:
        """Create the options flow."""
        return HfBleLightOptionsFlow()


class HfBleLightOptionsFlow(OptionsFlow):
    """Handle options flow for HF BLE Light."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            cleaned = {
                CONF_ADAPTER_MAC: str(user_input[CONF_ADAPTER_MAC]).strip().upper(),
                CONF_ESPHOME_SERVICE: str(user_input.get(CONF_ESPHOME_SERVICE, DEFAULT_ESPHOME_SERVICE)).strip(),
                CONF_DEVICE_ID: int(user_input[CONF_DEVICE_ID]),
                CONF_GROUP_INDEX: int(user_input[CONF_GROUP_INDEX]),
                CONF_PROTOCOL_MODE: user_input[CONF_PROTOCOL_MODE],
                CONF_TRANSPORT_MODE: user_input[CONF_TRANSPORT_MODE],
                CONF_REPEATS: int(user_input[CONF_REPEATS]),
                CONF_STEP_DURATION_MS: int(user_input[CONF_STEP_DURATION_MS]),
                CONF_MIN_KELVIN: int(user_input[CONF_MIN_KELVIN]),
                CONF_MAX_KELVIN: int(user_input[CONF_MAX_KELVIN]),
                CONF_MIN_BRIGHTNESS_PCT: int(user_input[CONF_MIN_BRIGHTNESS_PCT]),
            }
            return self.async_create_entry(title="", data=cleaned)

        current = {**self.config_entry.data, **self.config_entry.options}
        discovered = await async_discover_adapters()
        adapter_choices = [(info.mac, info.label) for info in discovered]
        current_mac = str(current.get(CONF_ADAPTER_MAC, "AUTO")).upper()
        if current_mac not in [mac for mac, _ in adapter_choices]:
            adapter_choices.insert(0, (current_mac, current_mac))

        schema = vol.Schema(
            {
                vol.Required(CONF_ADAPTER_MAC, default=current_mac): _build_adapter_selector(adapter_choices),
                vol.Required(CONF_DEVICE_ID, default=int(current[CONF_DEVICE_ID])): NumberSelector(
                    NumberSelectorConfig(min=1, max=0xFFFFFFFF, step=1, mode=NumberSelectorMode.BOX)
                ),
                vol.Required(CONF_GROUP_INDEX, default=int(current.get(CONF_GROUP_INDEX, DEFAULT_GROUP_INDEX))): NumberSelector(
                    NumberSelectorConfig(min=1, max=15, step=1, mode=NumberSelectorMode.BOX)
                ),
                vol.Required(CONF_PROTOCOL_MODE, default=current.get(CONF_PROTOCOL_MODE, DEFAULT_PROTOCOL_MODE)): _protocol_selector(),
                vol.Required(CONF_TRANSPORT_MODE, default=current.get(CONF_TRANSPORT_MODE, DEFAULT_TRANSPORT_MODE)): _transport_selector(),
                vol.Optional(
                    CONF_ESPHOME_SERVICE,
                    default=str(current.get(CONF_ESPHOME_SERVICE, DEFAULT_ESPHOME_SERVICE)),
                ): str,
                vol.Required(CONF_REPEATS, default=int(current.get(CONF_REPEATS, DEFAULT_REPEATS))): NumberSelector(
                    NumberSelectorConfig(min=1, max=20, step=1, mode=NumberSelectorMode.SLIDER)
                ),
                vol.Required(CONF_STEP_DURATION_MS, default=int(current.get(CONF_STEP_DURATION_MS, DEFAULT_STEP_DURATION_MS))): NumberSelector(
                    NumberSelectorConfig(min=40, max=500, step=10, unit_of_measurement="ms", mode=NumberSelectorMode.SLIDER)
                ),
                vol.Required(CONF_MIN_KELVIN, default=int(current.get(CONF_MIN_KELVIN, DEFAULT_MIN_KELVIN))): NumberSelector(
                    NumberSelectorConfig(min=2000, max=4000, step=100, unit_of_measurement="K", mode=NumberSelectorMode.BOX)
                ),
                vol.Required(CONF_MAX_KELVIN, default=int(current.get(CONF_MAX_KELVIN, DEFAULT_MAX_KELVIN))): NumberSelector(
                    NumberSelectorConfig(min=4500, max=7000, step=100, unit_of_measurement="K", mode=NumberSelectorMode.BOX)
                ),
                vol.Required(CONF_MIN_BRIGHTNESS_PCT, default=int(current.get(CONF_MIN_BRIGHTNESS_PCT, DEFAULT_MIN_BRIGHTNESS_PCT))): NumberSelector(
                    NumberSelectorConfig(min=1, max=20, step=1, unit_of_measurement="%", mode=NumberSelectorMode.SLIDER)
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
