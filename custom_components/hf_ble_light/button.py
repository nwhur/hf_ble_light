"""Button platform for HF BLE Light pairing and unpairing."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import HfBleLightConfigEntry, HfBleLightRuntime
from .const import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HfBleLightConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up pair and unpair buttons."""
    runtime = entry.runtime_data
    async_add_entities(
        [
            HfBlePairButton(runtime, is_pair=True),
            HfBlePairButton(runtime, is_pair=False),
        ]
    )


class HfBlePairButton(ButtonEntity):
    """Button entity to broadcast a Pair or Unpair command."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, runtime: HfBleLightRuntime, *, is_pair: bool) -> None:
        self._runtime = runtime
        self._is_pair = is_pair
        key = "pair" if is_pair else "unpair"
        self._attr_unique_id = f"{runtime.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_icon = "mdi:link-variant" if is_pair else "mdi:link-variant-off"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, runtime.entry_id)})

    async def async_press(self) -> None:
        """Send pair or unpair command."""
        packets = self._runtime.session.pack_pair() if self._is_pair else self._runtime.session.pack_unpair()
        await self._runtime.async_send(packets)
