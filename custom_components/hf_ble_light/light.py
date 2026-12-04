"""Light platform for HF BLE Light."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_EFFECT,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import HfBleLightConfigEntry, HfBleLightRuntime
from .const import (
    DOMAIN,
    EFFECT_COLD_FULL,
    EFFECT_NEUTRAL_FULL,
    EFFECT_NIGHT,
    EFFECT_WARM_FULL,
    LIGHT_EFFECTS,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HfBleLightConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the HF BLE Light entity."""
    async_add_entities([HfBleLightEntity(entry.runtime_data)])


class HfBleLightEntity(RestoreEntity, LightEntity):
    """Representation of an HF BLE CCT ceiling/pendant light."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_assumed_state = True
    _attr_supported_color_modes = {ColorMode.COLOR_TEMP}
    _attr_color_mode = ColorMode.COLOR_TEMP
    _attr_supported_features = LightEntityFeature.EFFECT
    _attr_effect_list = LIGHT_EFFECTS

    def __init__(self, runtime: HfBleLightRuntime) -> None:
        self._runtime = runtime
        self._attr_unique_id = f"{runtime.entry_id}_light"
        self._attr_min_color_temp_kelvin = runtime.min_kelvin
        self._attr_max_color_temp_kelvin = runtime.max_kelvin
        self._attr_is_on = False
        self._attr_brightness = 255
        self._attr_color_temp_kelvin = (runtime.min_kelvin + runtime.max_kelvin) // 2
        self._attr_effect = None
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, runtime.entry_id)},
            name=runtime.title,
            manufacturer="HF / Zhimei",
            model=f"BLE Light ({runtime.protocol_mode})",
        )

    async def async_added_to_hass(self) -> None:
        """Restore previous light state on startup."""
        await super().async_added_to_hass()
        if (last_state := await self.async_get_last_state()) is not None:
            self._attr_is_on = last_state.state == STATE_ON
            if (brightness := last_state.attributes.get(ATTR_BRIGHTNESS)) is not None:
                self._attr_brightness = int(brightness)
            if (kelvin := last_state.attributes.get(ATTR_COLOR_TEMP_KELVIN)) is not None:
                self._attr_color_temp_kelvin = max(
                    self._attr_min_color_temp_kelvin,
                    min(self._attr_max_color_temp_kelvin, int(kelvin)),
                )

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on or update brightness/color temperature/effect."""
        was_on = bool(self._attr_is_on)
        self._attr_is_on = True

        effect: str | None = kwargs.get(ATTR_EFFECT)
        if effect is not None:
            self._attr_effect = effect
            packets: list[bytes] | None = None
            if effect == EFFECT_NIGHT:
                self._attr_brightness = 26
                packets = self._runtime.session.pack_night_light()
            elif effect == EFFECT_COLD_FULL:
                self._attr_brightness = 255
                self._attr_color_temp_kelvin = self._attr_max_color_temp_kelvin
                packets = self._runtime.session.pack_cold_full()
            elif effect == EFFECT_WARM_FULL:
                self._attr_brightness = 255
                self._attr_color_temp_kelvin = self._attr_min_color_temp_kelvin
                packets = self._runtime.session.pack_warm_full()
            elif effect == EFFECT_NEUTRAL_FULL:
                self._attr_brightness = 255
                self._attr_color_temp_kelvin = (self._attr_min_color_temp_kelvin + self._attr_max_color_temp_kelvin) // 2
                packets = self._runtime.session.pack_neutral_full()
            self.async_write_ha_state()
            if packets is not None:
                await self._runtime.async_send(packets, coalesce_suffix="effect", wait=False)
            return

        self._attr_effect = None
        has_brightness = ATTR_BRIGHTNESS in kwargs
        has_ct = ATTR_COLOR_TEMP_KELVIN in kwargs
        commands: list[tuple[list[bytes], str]] = []

        if not was_on or (not has_brightness and not has_ct):
            commands.append((self._runtime.session.pack_power(True), "power"))

        if has_brightness:
            brightness = max(1, min(255, int(kwargs[ATTR_BRIGHTNESS])))
            self._attr_brightness = brightness
            min_ratio = self._runtime.min_brightness_pct / 100.0
            ratio = min_ratio + ((brightness - 1) / 254.0) * (1.0 - min_ratio)
            commands.append((self._runtime.session.pack_brightness(ratio), "br"))

        if has_ct:
            kelvin = max(
                self._attr_min_color_temp_kelvin,
                min(self._attr_max_color_temp_kelvin, int(kwargs[ATTR_COLOR_TEMP_KELVIN])),
            )
            self._attr_color_temp_kelvin = kelvin
            span = max(1, self._attr_max_color_temp_kelvin - self._attr_min_color_temp_kelvin)
            ct_ratio = (kelvin - self._attr_min_color_temp_kelvin) / span
            commands.append((self._runtime.session.pack_color_temp(ct_ratio), "ct"))

        self.async_write_ha_state()
        for packets, suffix in commands:
            await self._runtime.async_send(packets, coalesce_suffix=suffix, wait=False)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the light."""
        self._attr_is_on = False
        self._attr_effect = None
        self.async_write_ha_state()
        await self._runtime.async_send(self._runtime.session.pack_power(False), coalesce_suffix="power", wait=False)
