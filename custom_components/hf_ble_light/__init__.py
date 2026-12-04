"""The HF BLE Light integration."""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import logging
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothCallbackMatcher,
    BluetoothChange,
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback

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
    PLATFORMS,
    TRANSPORT_ESPHOME,
)
from .protocol import HfProtocolSession, decode_hf
from .transmitter import BleAdvTransmitter, EsphomeBleTransmitter

_LOGGER = logging.getLogger(__name__)

HF_SHORT_UUID = "00004648-0000-1000-8000-00805f9b34fb"
HF_MFR_IDS = (78, 0x4648, 0x5558, 0xFFFF)


@dataclass
class HfBleLightRuntime:
    """Runtime objects held by a config entry."""

    entry_id: str
    title: str
    adapter_mac: str
    esphome_service: str
    device_id: int
    group_index: int
    protocol_mode: str
    transport_mode: str
    repeats: int
    step_duration_ms: int
    min_kelvin: int
    max_kelvin: int
    min_brightness_pct: int
    session: HfProtocolSession
    transmitter: BleAdvTransmitter | EsphomeBleTransmitter

    async def async_send(
        self,
        ad_packets: list[bytes],
        *,
        coalesce_suffix: str | None = None,
        wait: bool = True,
    ) -> None:
        """Transmit encoded BLE advertising packets."""
        coalesce_key = f"{self.entry_id}:{coalesce_suffix}" if coalesce_suffix else None
        await self.transmitter.async_send(
            ad_packets,
            repeats=self.repeats,
            step_duration_ms=self.step_duration_ms,
            transport_mode=self.transport_mode,
            coalesce_key=coalesce_key,
            wait=wait,
        )


type HfBleLightConfigEntry = ConfigEntry[HfBleLightRuntime]


def _get_merged_config(entry: ConfigEntry) -> dict[str, Any]:
    return {**entry.data, **entry.options}


def _get_or_create_transmitter(hass: HomeAssistant, adapter_mac: str) -> BleAdvTransmitter:
    domain_data = hass.data.setdefault(DOMAIN, {})
    transmitters: dict[str, BleAdvTransmitter] = domain_data.setdefault("transmitters", {})
    key = adapter_mac.upper()
    transmitter = transmitters.get(key)
    if transmitter is None:
        transmitter = BleAdvTransmitter(key)
        transmitters[key] = transmitter
    transmitter.acquire()
    return transmitter


def _reconstruct_uuid_payload(service_uuids: list[str]) -> bytes:
    """Reconstruct little-endian 16-bit Service UUID payload bytes."""
    buf = bytearray()
    for uuid_str in service_uuids:
        low = uuid_str.lower()
        if len(low) == 36 and low.startswith("0000") and low.endswith("-0000-1000-8000-00805f9b34fb"):
            try:
                buf.extend(bytes.fromhex(low[4:8])[::-1])
            except ValueError:
                continue
    return bytes(buf)


def _is_hf_advertisement(service_info: BluetoothServiceInfoBleak) -> bool:
    """Return True if advertisement looks like HF / Zhimei / BleLight traffic."""
    uuids = [u.lower() for u in (service_info.service_uuids or [])]
    if HF_SHORT_UUID in uuids or len(uuids) >= 5:
        return True
    mfr = service_info.manufacturer_data or {}
    for k, val in mfr.items():
        if k in HF_MFR_IDS or b"HFKJ" in val or b"HFK" in val:
            return True
    raw = getattr(service_info, "raw", None)
    if isinstance(raw, (bytes, bytearray)) and (b"HFKJ" in raw or b"HFK" in raw):
        return True
    return False


def _ensure_sniffer_registered(hass: HomeAssistant) -> None:
    """Register passive BLE advertisement sniffer once for the domain."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    rx_captured: deque[dict[str, Any]] = domain_data.setdefault("rx_captured", deque(maxlen=50))
    if domain_data.get("sniffer_unsub") is not None:
        return

    @callback
    def _on_ble_adv(service_info: BluetoothServiceInfoBleak, change: BluetoothChange) -> None:
        if not _is_hf_advertisement(service_info):
            return

        uuids = list(service_info.service_uuids or [])
        reconstructed = _reconstruct_uuid_payload(uuids)
        raw_bytes = getattr(service_info, "raw", None)
        mfr_hex = {f"0x{k:04X}": bytes(v).hex().upper() for k, v in (service_info.manufacturer_data or {}).items()}

        decoded_obj = None
        for candidate in (
            raw_bytes if isinstance(raw_bytes, (bytes, bytearray)) else b"",
            reconstructed,
            *(bytes(v) for v in (service_info.manufacturer_data or {}).values()),
        ):
            if candidate:
                res = decode_hf(bytes(candidate))
                if res is not None:
                    decoded_obj = {
                        **asdict(res),
                        "para": res.para.hex().upper(),
                        "ctrl_hex": f"0x{res.ctrl_code:02X}",
                    }
                    break

        record = {
            "time": datetime.now(timezone.utc).isoformat(),
            "change": str(change),
            "source": service_info.source,
            "address": service_info.address,
            "rssi": service_info.rssi,
            "connectable": service_info.connectable,
            "service_uuids": uuids,
            "manufacturer_data": mfr_hex,
            "reconstructed_hex": reconstructed.hex().upper(),
            "raw_hex": bytes(raw_bytes).hex().upper() if isinstance(raw_bytes, (bytes, bytearray)) else None,
            "decoded": decoded_obj,
        }
        rx_captured.append(record)
        _LOGGER.info(
            "RX HF BLE adv src=%s addr=%s rssi=%s payload=%s decoded=%s",
            service_info.source,
            service_info.address,
            service_info.rssi,
            reconstructed.hex().upper() or mfr_hex,
            decoded_obj,
        )

    try:
        domain_data["sniffer_unsub"] = bluetooth.async_register_callback(
            hass,
            _on_ble_adv,
            BluetoothCallbackMatcher(),
            BluetoothScanningMode.PASSIVE,
        )
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("Could not register BLE passive sniffer: %s", exc)


async def async_setup_entry(hass: HomeAssistant, entry: HfBleLightConfigEntry) -> bool:
    """Set up HF BLE Light from a config entry."""
    cfg = _get_merged_config(entry)
    adapter_mac = str(cfg.get(CONF_ADAPTER_MAC, "AUTO")).upper()
    esphome_service = str(cfg.get(CONF_ESPHOME_SERVICE, DEFAULT_ESPHOME_SERVICE)).strip()
    device_id = int(cfg[CONF_DEVICE_ID])
    group_index = int(cfg.get(CONF_GROUP_INDEX, DEFAULT_GROUP_INDEX))
    protocol_mode = str(cfg.get(CONF_PROTOCOL_MODE, DEFAULT_PROTOCOL_MODE))
    transport_mode = str(cfg.get(CONF_TRANSPORT_MODE, DEFAULT_TRANSPORT_MODE))

    _ensure_sniffer_registered(hass)
    domain_data = hass.data.setdefault(DOMAIN, {})
    active_entries: set[str] = domain_data.setdefault("active_entries", set())
    active_entries.add(entry.entry_id)

    transmitter: BleAdvTransmitter | EsphomeBleTransmitter
    if transport_mode == TRANSPORT_ESPHOME:
        transmitter = EsphomeBleTransmitter(hass, esphome_service or DEFAULT_ESPHOME_SERVICE)
    else:
        transmitter = _get_or_create_transmitter(hass, adapter_mac)

    session = HfProtocolSession(device_id=device_id, group=group_index, protocol_mode=protocol_mode)

    entry.runtime_data = HfBleLightRuntime(
        entry_id=entry.entry_id,
        title=entry.title,
        adapter_mac=adapter_mac,
        esphome_service=esphome_service or DEFAULT_ESPHOME_SERVICE,
        device_id=device_id,
        group_index=group_index,
        protocol_mode=protocol_mode,
        transport_mode=transport_mode,
        repeats=int(cfg.get(CONF_REPEATS, DEFAULT_REPEATS)),
        step_duration_ms=int(cfg.get(CONF_STEP_DURATION_MS, DEFAULT_STEP_DURATION_MS)),
        min_kelvin=int(cfg.get(CONF_MIN_KELVIN, DEFAULT_MIN_KELVIN)),
        max_kelvin=int(cfg.get(CONF_MAX_KELVIN, DEFAULT_MAX_KELVIN)),
        min_brightness_pct=int(cfg.get(CONF_MIN_BRIGHTNESS_PCT, DEFAULT_MIN_BRIGHTNESS_PCT)),
        session=session,
        transmitter=transmitter,
    )

    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_reload_entry(hass: HomeAssistant, entry: HfBleLightConfigEntry) -> None:
    """Reload entry when options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: HfBleLightConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        runtime = entry.runtime_data
        await runtime.transmitter.release()
        domain_data = hass.data.get(DOMAIN, {})
        active_entries: set[str] = domain_data.get("active_entries", set())
        active_entries.discard(entry.entry_id)
        if isinstance(runtime.transmitter, BleAdvTransmitter):
            transmitters: dict[str, BleAdvTransmitter] = domain_data.get("transmitters", {})
            if runtime.transmitter._ref_count == 0:  # noqa: SLF001
                transmitters.pop(runtime.adapter_mac, None)
        if not active_entries:
            unsub: CALLBACK_TYPE | None = domain_data.pop("sniffer_unsub", None)
            if unsub is not None:
                unsub()
    return unload_ok
