"""Diagnostics support for HF BLE Light."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from . import HfBleLightConfigEntry
from .const import DOMAIN


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: HfBleLightConfigEntry,
) -> dict[str, Any]:
    """Return diagnostics for a config entry including TX and captured RX BLE packets."""
    runtime = entry.runtime_data
    domain_data = hass.data.get(DOMAIN, {})
    return {
        "entry": {
            "title": entry.title,
            "adapter_mac": runtime.adapter_mac,
            "esphome_service": runtime.esphome_service,
            "device_id": runtime.device_id,
            "group_index": runtime.group_index,
            "protocol_mode": runtime.protocol_mode,
            "transport_mode": runtime.transport_mode,
            "repeats": runtime.repeats,
            "step_duration_ms": runtime.step_duration_ms,
        },
        "tx_log": runtime.transmitter.tx_log,
        "rx_captured": list(domain_data.get("rx_captured", [])),
    }
