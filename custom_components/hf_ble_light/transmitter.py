"""Async BLE Advertising transmitter using BlueZ Kernel MGMT or Legacy HCI."""

from __future__ import annotations

import asyncio
from collections import deque
import contextlib
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import socket
import struct
from typing import Any

from .const import TRANSPORT_LEGACY_HCI, TRANSPORT_MGMT

_LOGGER = logging.getLogger(__name__)

try:
    from btsocket import btmgmt_socket
except ImportError:  # pragma: no cover - unavailable on non-Linux dev machines
    btmgmt_socket = None  # type: ignore[assignment]

SOCK_AF_BLUETOOTH = getattr(socket, "AF_BLUETOOTH", 31)
SOCK_BTPROTO_HCI = getattr(socket, "BTPROTO_HCI", 1)
SOCK_HCI_FILTER = getattr(socket, "HCI_FILTER", 2)
SOCK_SOL_HCI = getattr(socket, "SOL_HCI", 0)

# BlueZ MGMT opcodes & events
MGMT_EV_CMD_COMPLETE = 0x0001
MGMT_EV_CMD_STATUS = 0x0002
MGMT_OP_READ_INDEX_LIST = 0x0003
MGMT_OP_READ_INFO = 0x0004
MGMT_OP_ADD_ADVERTISING = 0x003E
MGMT_OP_REMOVE_ADVERTISING = 0x003F
MGMT_OP_ADD_EXT_ADV_PARAMS = 0x0054
MGMT_OP_ADD_EXT_ADV_DATA = 0x0055
MGMT_DEV_NONE = 0xFFFF

# BlueZ MGMT advertising flags
MGMT_ADV_FLAG_CONNECTABLE = 0x00000001
MGMT_ADV_FLAG_DISCOV = 0x00000002
MGMT_ADV_FLAG_MANAGED_FLAGS = 0x00000008
MGMT_ADV_FLAG_MIN_INTERVAL = 0x00000800
MGMT_ADV_FLAG_MAX_INTERVAL = 0x00001000
MGMT_ADV_FLAG_TX_POWER = 0x00002000

DEFAULT_ADV_INTERVAL_UNITS = 0x0020  # 32 * 0.625ms = 20ms
DEFAULT_ADV_TX_POWER_DBM = 12

# HCI constants (Legacy LE Advertising only)
HCI_COMMAND_PKT = 0x01
HCI_EVENT_PKT = 0x04
EVT_CMD_COMPLETE = 0x0E
OGF_LE_CTL = 0x08
OCF_LE_SET_ADVERTISING_PARAMETERS = 0x06
OCF_LE_SET_ADVERTISING_DATA = 0x08
OCF_LE_SET_ADVERTISE_ENABLE = 0x0A
HCI_SUCCESS = 0x00

HCI_CMD_COMPLETE_FILTER = struct.pack(
    "<LLLHxx",
    1 << HCI_EVENT_PKT,
    1 << EVT_CMD_COMPLETE,
    0,
    0,
)


class TransmitterError(Exception):
    """Raised when BLE advertising fails."""


@dataclass(frozen=True)
class BluetoothAdapterInfo:
    """Discovered local Bluetooth HCI adapter."""

    dev_id: int
    mac: str
    name: str

    @property
    def label(self) -> str:
        """Human-readable label for Config Flow."""
        return f"hci{self.dev_id} ({self.mac}) - {self.name}" if self.name else f"hci{self.dev_id} ({self.mac})"


@dataclass
class _QueuedTransmission:
    """Queued BLE advertising job."""

    coalesce_key: str | None
    ad_packets: list[bytes]
    repeats: int
    step_duration_ms: int
    transport_mode: str
    future: asyncio.Future[None] | None


def build_mgmt_ext_adv_params(
    instance: int,
    flags: int,
    min_interval: int = DEFAULT_ADV_INTERVAL_UNITS,
    max_interval: int = DEFAULT_ADV_INTERVAL_UNITS,
    tx_power: int = DEFAULT_ADV_TX_POWER_DBM,
) -> bytes:
    """Build BlueZ MGMT_OP_ADD_EXT_ADV_PARAMS (0x0054) payload (18 bytes)."""
    return struct.pack("<BIHHIIb", instance, flags, 0, 0, min_interval, max_interval, tx_power)


def build_mgmt_ext_adv_data(instance: int, ad_data: bytes) -> bytes:
    """Build BlueZ MGMT_OP_ADD_EXT_ADV_DATA (0x0055) payload."""
    return struct.pack("<BBB", instance, len(ad_data), 0) + ad_data


def _strip_ad_flags(ad_data: bytes) -> bytes:
    """Strip leading Flags AD structure (02 01 xx) when kernel manages flags."""
    if len(ad_data) >= 3 and ad_data[0] == 0x02 and ad_data[1] == 0x01:
        return ad_data[3:]
    return ad_data


async def _async_recv_packet(sock: socket.socket, bufsize: int = 4096) -> bytes:
    """Non-blocking socket recv with stuck-readable EAGAIN protection."""
    try:
        return sock.recv(bufsize)
    except (BlockingIOError, InterruptedError):
        pass

    loop = asyncio.get_running_loop()
    fut: asyncio.Future[bytes] = loop.create_future()
    fd = sock.fileno()

    def _on_readable() -> None:
        if fut.done():
            return
        try:
            data = sock.recv(bufsize)
        except InterruptedError:
            return
        except BlockingIOError:
            fut.set_exception(BrokenPipeError("Bluetooth socket stuck-readable EAGAIN"))
        except Exception as exc:  # noqa: BLE001
            fut.set_exception(exc)
        else:
            fut.set_result(data)

    loop.add_reader(fd, _on_readable)
    try:
        return await fut
    finally:
        loop.remove_reader(fd)


class _MgmtClient:
    """Minimal async BlueZ MGMT socket client."""

    CMD_TIMEOUT = 5.0

    def __init__(self) -> None:
        self._sock: socket.socket | None = None
        self._recv_task: asyncio.Task[None] | None = None
        self._cmd_lock = asyncio.Lock()
        self._pending_opcode: int | None = None
        self._pending_dev_id: int | None = None
        self._pending_fut: asyncio.Future[tuple[int, bytes]] | None = None

    @property
    def is_open(self) -> bool:
        return self._sock is not None

    async def open(self) -> None:
        if self._sock is not None:
            return
        if btmgmt_socket is None:
            raise TransmitterError("btsocket package is not available on this host")
        self._sock = await asyncio.get_running_loop().run_in_executor(None, btmgmt_socket.open)
        self._sock.setblocking(False)
        self._recv_task = asyncio.create_task(self._recv_loop())

    def close(self) -> None:
        if self._recv_task is not None and not self._recv_task.done():
            self._recv_task.cancel()
        self._recv_task = None
        if self._pending_fut is not None and not self._pending_fut.done():
            self._pending_fut.set_exception(TransmitterError("MGMT socket closed"))
        self._pending_fut = None
        if self._sock is not None:
            sock = self._sock
            self._sock = None
            with contextlib.suppress(Exception):
                if btmgmt_socket is not None:
                    btmgmt_socket.close(sock)
                else:
                    sock.close()

    async def _recv_loop(self) -> None:
        try:
            while self._sock is not None:
                data = await _async_recv_packet(self._sock, 4096)
                if not data:
                    break
                if len(data) < 6:
                    continue
                ev_code, dev_id, param_len = struct.unpack_from("<HHH", data, 0)
                params = data[6 : 6 + param_len]
                if ev_code in (MGMT_EV_CMD_COMPLETE, MGMT_EV_CMD_STATUS) and len(params) >= 3:
                    cmd_opcode, status = struct.unpack_from("<HB", params, 0)
                    if (
                        self._pending_fut is not None
                        and not self._pending_fut.done()
                        and cmd_opcode == self._pending_opcode
                        and dev_id == self._pending_dev_id
                    ):
                        self._pending_fut.set_result((status, params[3:]))
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("MGMT recv loop ended: %s", exc)
        finally:
            if self._sock is not None:
                sock = self._sock
                self._sock = None
                with contextlib.suppress(Exception):
                    if btmgmt_socket is not None:
                        btmgmt_socket.close(sock)
                    else:
                        sock.close()
            if self._pending_fut is not None and not self._pending_fut.done():
                self._pending_fut.set_exception(TransmitterError("MGMT socket disconnected"))

    async def send_cmd(self, dev_id: int, opcode: int, params: bytes = b"") -> tuple[int, bytes]:
        if self._sock is None:
            await self.open()
        assert self._sock is not None
        pkt = struct.pack("<HHH", opcode, dev_id, len(params)) + params
        async with self._cmd_lock:
            loop = asyncio.get_running_loop()
            self._pending_opcode = opcode
            self._pending_dev_id = dev_id
            self._pending_fut = loop.create_future()
            try:
                await loop.run_in_executor(None, self._sock.sendall, pkt)
                return await asyncio.wait_for(self._pending_fut, self.CMD_TIMEOUT)
            finally:
                self._pending_fut = None
                self._pending_opcode = None
                self._pending_dev_id = None

    async def list_adapters(self) -> list[BluetoothAdapterInfo]:
        status, idx_data = await self.send_cmd(MGMT_DEV_NONE, MGMT_OP_READ_INDEX_LIST)
        if status != 0 or len(idx_data) < 2:
            raise TransmitterError(f"MGMT_OP_READ_INDEX_LIST failed (status=0x{status:02X})")
        count = struct.unpack_from("<H", idx_data, 0)[0]
        adapters: list[BluetoothAdapterInfo] = []
        for i in range(count):
            dev_id = struct.unpack_from("<H", idx_data, 2 + i * 2)[0]
            info_status, info_data = await self.send_cmd(dev_id, MGMT_OP_READ_INFO)
            if info_status != 0 or len(info_data) < 6:
                continue
            mac = ":".join(f"{b:02X}" for b in reversed(info_data[0:6]))
            name = ""
            if len(info_data) >= 280:
                raw_name = info_data[28:276].split(b"\x00", 1)[0]
                name = raw_name.decode("utf-8", "ignore").strip()
            adapters.append(BluetoothAdapterInfo(dev_id=dev_id, mac=mac, name=name))
        return adapters


class _LegacyHciClient:
    """Minimal async raw HCI socket client for Legacy BLE Advertising only."""

    CMD_TIMEOUT = 1.5

    def __init__(self, dev_id: int) -> None:
        self._dev_id = dev_id
        self._sock: socket.socket | None = None
        self._recv_task: asyncio.Task[None] | None = None
        self._cmd_lock = asyncio.Lock()
        self._pending_opcode: int | None = None
        self._pending_fut: asyncio.Future[tuple[int, bytes]] | None = None

    async def open(self) -> None:
        if self._sock is not None:
            return
        if not hasattr(socket, "AF_BLUETOOTH"):
            raise TransmitterError("AF_BLUETOOTH is not supported on this host")
        loop = asyncio.get_running_loop()
        sock = socket.socket(SOCK_AF_BLUETOOTH, socket.SOCK_RAW, SOCK_BTPROTO_HCI)
        try:
            await loop.run_in_executor(None, sock.bind, (self._dev_id,))
            await loop.run_in_executor(None, sock.setsockopt, SOCK_SOL_HCI, SOCK_HCI_FILTER, HCI_CMD_COMPLETE_FILTER)
            sock.setblocking(False)
        except Exception:
            sock.close()
            raise
        self._sock = sock
        self._recv_task = asyncio.create_task(self._recv_loop())

    def close(self) -> None:
        if self._recv_task is not None and not self._recv_task.done():
            self._recv_task.cancel()
        self._recv_task = None
        if self._pending_fut is not None and not self._pending_fut.done():
            self._pending_fut.set_exception(TransmitterError("HCI socket closed"))
        self._pending_fut = None
        if self._sock is not None:
            sock = self._sock
            self._sock = None
            with contextlib.suppress(Exception):
                sock.close()

    async def _recv_loop(self) -> None:
        try:
            while self._sock is not None:
                data = await _async_recv_packet(self._sock, 4096)
                if not data:
                    break
                if len(data) >= 7 and data[0] == HCI_EVENT_PKT and data[1] == EVT_CMD_COMPLETE:
                    opcode = int.from_bytes(data[4:6], "little")
                    if (
                        self._pending_fut is not None
                        and not self._pending_fut.done()
                        and opcode == self._pending_opcode
                    ):
                        self._pending_fut.set_result((data[6], data[7:]))
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("HCI recv loop ended: %s", exc)
        finally:
            if self._sock is not None:
                sock = self._sock
                self._sock = None
                with contextlib.suppress(Exception):
                    sock.close()
            if self._pending_fut is not None and not self._pending_fut.done():
                self._pending_fut.set_exception(TransmitterError("HCI socket disconnected"))

    async def send_le_cmd(self, ocf: int, params: bytes) -> int:
        if self._sock is None:
            await self.open()
        assert self._sock is not None
        opcode = (OGF_LE_CTL << 10) | ocf
        pkt = struct.pack("<BHB", HCI_COMMAND_PKT, opcode, len(params)) + params
        async with self._cmd_lock:
            loop = asyncio.get_running_loop()
            self._pending_opcode = opcode
            self._pending_fut = loop.create_future()
            try:
                await loop.run_in_executor(None, self._sock.sendall, pkt)
                status, _ = await asyncio.wait_for(self._pending_fut, self.CMD_TIMEOUT)
                return status
            finally:
                self._pending_fut = None
                self._pending_opcode = None


async def async_discover_adapters() -> list[BluetoothAdapterInfo]:
    """Discover local Bluetooth HCI adapters via BlueZ MGMT API."""
    if btmgmt_socket is None:
        return []
    client = _MgmtClient()
    try:
        await client.open()
        return await client.list_adapters()
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("Bluetooth adapter discovery failed: %s", exc)
        return []
    finally:
        client.close()


class _BaseQueuedTransmitter:
    """Shared background queue, coalescing, and preemption for BLE transmitters."""

    def __init__(self) -> None:
        self._queue: list[_QueuedTransmission] = []
        self._queue_event = asyncio.Event()
        self._worker_task: asyncio.Task[None] | None = None
        self._running = False
        self._active_coalesce_key: str | None = None
        self._preempt_active = False
        self._tx_log: deque[dict[str, Any]] = deque(maxlen=30)

    @property
    def tx_log(self) -> list[dict[str, Any]]:
        """Return recent TX packet records."""
        return list(self._tx_log)

    def _start_worker(self) -> None:
        if not self._running:
            self._running = True
            self._worker_task = asyncio.create_task(self._worker_loop())

    async def _stop_worker(self) -> None:
        self._running = False
        self._queue_event.set()
        if self._worker_task is not None and not self._worker_task.done():
            self._worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker_task
        self._worker_task = None
        while self._queue:
            job = self._queue.pop(0)
            if job.future is not None and not job.future.done():
                job.future.cancel()

    async def async_send(
        self,
        ad_packets: list[bytes],
        *,
        repeats: int,
        step_duration_ms: int,
        transport_mode: str,
        coalesce_key: str | None = None,
        wait: bool = True,
    ) -> None:
        """Enqueue BLE advertising packets and optionally await completion."""
        self._start_worker()
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[None] | None = loop.create_future() if wait else None

        if coalesce_key is not None:
            kept: list[_QueuedTransmission] = []
            for item in self._queue:
                if item.coalesce_key == coalesce_key:
                    if item.future is not None and not item.future.done():
                        item.future.set_result(None)
                else:
                    kept.append(item)
            self._queue = kept
            if self._active_coalesce_key == coalesce_key:
                self._preempt_active = True

        self._queue.append(
            _QueuedTransmission(
                coalesce_key=coalesce_key,
                ad_packets=ad_packets,
                repeats=max(1, repeats),
                step_duration_ms=max(40, step_duration_ms),
                transport_mode=transport_mode,
                future=fut,
            )
        )
        self._queue_event.set()
        if fut is not None:
            await fut

    async def _worker_loop(self) -> None:
        while self._running:
            await self._queue_event.wait()
            self._queue_event.clear()
            while self._queue and self._running:
                job = self._queue.pop(0)
                self._active_coalesce_key = job.coalesce_key
                self._preempt_active = False
                try:
                    await self._execute_job(job)
                    if job.future is not None and not job.future.done():
                        job.future.set_result(None)
                except Exception as exc:  # noqa: BLE001
                    self._log_job_error(exc)
                    if job.future is not None and not job.future.done():
                        job.future.set_exception(exc)
                finally:
                    self._active_coalesce_key = None
                    self._preempt_active = False

    async def _execute_job(self, job: _QueuedTransmission) -> None:
        raise NotImplementedError

    def _log_job_error(self, exc: Exception) -> None:
        _LOGGER.warning("BLE transmission failed: %s", exc)


class BleAdvTransmitter(_BaseQueuedTransmitter):
    """Serialized per-adapter BLE advertising queue with MGMT and Legacy HCI support."""

    ADV_INSTANCE = 1

    def __init__(self, adapter_mac: str) -> None:
        super().__init__()
        self.adapter_mac = adapter_mac.upper()
        self._dev_id: int | None = None
        self._mgmt = _MgmtClient()
        self._hci: _LegacyHciClient | None = None
        self._ref_count = 0
        self._mgmt_strategy: str | None = None
        self._mgmt_tx_power: int = DEFAULT_ADV_TX_POWER_DBM

    def acquire(self) -> None:
        """Register an active config entry consumer and start worker."""
        self._ref_count += 1
        self._start_worker()

    async def release(self) -> None:
        """Unregister a consumer and stop worker if no consumers remain."""
        self._ref_count = max(0, self._ref_count - 1)
        if self._ref_count == 0:
            await self.async_close()

    async def async_close(self) -> None:
        """Stop worker and close underlying sockets."""
        await self._stop_worker()
        self._mgmt.close()
        if self._hci is not None:
            self._hci.close()
            self._hci = None

    def _log_job_error(self, exc: Exception) -> None:
        _LOGGER.warning("BLE transmission failed on %s: %s", self.adapter_mac, exc)

    async def _resolve_dev_id(self) -> int:
        if self._dev_id is not None:
            return self._dev_id
        adapters = await self._mgmt.list_adapters()
        for info in adapters:
            if info.mac.upper() == self.adapter_mac:
                self._dev_id = info.dev_id
                return info.dev_id
        if self.adapter_mac in ("AUTO", "") and adapters:
            self._dev_id = adapters[0].dev_id
            return adapters[0].dev_id
        raise TransmitterError(f"Bluetooth adapter {self.adapter_mac} not found (available: {[a.mac for a in adapters]})")

    async def _execute_job(self, job: _QueuedTransmission) -> None:
        dev_id = await self._resolve_dev_id()
        if len(job.ad_packets) == 1:
            # Single-packet protocol: keep one continuous advertising window for full repeat duration
            total_s = max(0.15, (job.repeats * job.step_duration_ms) / 1000.0)
            await self._send_one(dev_id, job.ad_packets[0], total_s, job.transport_mode)
            return

        # Multi-packet protocol: alternate packets just like APK AdvertiseManager
        step_s = job.step_duration_ms / 1000.0
        for rep in range(job.repeats):
            for pkt in job.ad_packets:
                if rep > 0 and self._preempt_active:
                    return
                await self._send_one(dev_id, pkt, step_s, job.transport_mode)

    async def _send_one(self, dev_id: int, ad_data: bytes, duration_s: float, transport_mode: str) -> None:
        if len(ad_data) > 31:
            raise TransmitterError(f"AD payload exceeds 31 bytes ({len(ad_data)})")
        strategy_label = self._mgmt_strategy or transport_mode
        _LOGGER.info(
            "TX on %s [%s/%s]: %s (%.2fs)",
            self.adapter_mac,
            transport_mode,
            strategy_label,
            ad_data.hex().upper(),
            duration_s,
        )
        self._tx_log.append(
            {
                "time": datetime.now(timezone.utc).isoformat(),
                "transport": transport_mode,
                "strategy": strategy_label,
                "hex": ad_data.hex().upper(),
                "duration_s": round(duration_s, 3),
            }
        )
        if transport_mode == TRANSPORT_LEGACY_HCI:
            await self._send_legacy_hci(dev_id, ad_data, duration_s)
        elif transport_mode == TRANSPORT_MGMT:
            await self._send_mgmt(dev_id, ad_data, duration_s)
        else:
            raise TransmitterError(f"Unknown transport mode: {transport_mode}")

    async def _try_ext_mgmt(
        self,
        dev_id: int,
        ad_data: bytes,
        *,
        managed_flags: bool,
        tx_power: int,
    ) -> tuple[bool, str]:
        """Attempt MGMT 0x0054 + 0x0055 advertising setup."""
        flags = MGMT_ADV_FLAG_CONNECTABLE | MGMT_ADV_FLAG_MIN_INTERVAL | MGMT_ADV_FLAG_MAX_INTERVAL
        if tx_power != 127:
            flags |= MGMT_ADV_FLAG_TX_POWER
        payload_data = _strip_ad_flags(ad_data) if managed_flags else ad_data
        if managed_flags:
            flags |= MGMT_ADV_FLAG_DISCOV | MGMT_ADV_FLAG_MANAGED_FLAGS

        params_pkt = build_mgmt_ext_adv_params(
            self.ADV_INSTANCE,
            flags,
            DEFAULT_ADV_INTERVAL_UNITS,
            DEFAULT_ADV_INTERVAL_UNITS,
            tx_power,
        )
        st_p, _ = await self._mgmt.send_cmd(dev_id, MGMT_OP_ADD_EXT_ADV_PARAMS, params_pkt)
        if st_p != 0:
            await self._mgmt.send_cmd(dev_id, MGMT_OP_REMOVE_ADVERTISING, bytes((self.ADV_INSTANCE,)))
            st_p, _ = await self._mgmt.send_cmd(dev_id, MGMT_OP_ADD_EXT_ADV_PARAMS, params_pkt)
            if st_p != 0:
                return False, f"params=0x{st_p:02X}"

        data_pkt = build_mgmt_ext_adv_data(self.ADV_INSTANCE, payload_data)
        st_d, _ = await self._mgmt.send_cmd(dev_id, MGMT_OP_ADD_EXT_ADV_DATA, data_pkt)
        if st_d != 0:
            await self._mgmt.send_cmd(dev_id, MGMT_OP_REMOVE_ADVERTISING, bytes((self.ADV_INSTANCE,)))
            return False, f"data=0x{st_d:02X}"
        return True, "ok"

    async def _send_mgmt(self, dev_id: int, ad_data: bytes, duration_s: float) -> None:
        try:
            await self._send_mgmt_once(dev_id, ad_data, duration_s)
        except (TimeoutError, TransmitterError) as exc:
            _LOGGER.warning(
                "MGMT send error on %s (%s); reopening MGMT socket and retrying once",
                self.adapter_mac,
                exc,
            )
            self._mgmt.close()
            self._dev_id = None
            await asyncio.sleep(0.1)
            new_dev_id = await self._resolve_dev_id()
            await self._send_mgmt_once(new_dev_id, ad_data, duration_s)

    async def _send_mgmt_once(self, dev_id: int, ad_data: bytes, duration_s: float) -> None:
        strategy = self._mgmt_strategy
        if strategy in (None, "ext_raw"):
            ok, err = await self._try_ext_mgmt(
                dev_id, ad_data, managed_flags=False, tx_power=self._mgmt_tx_power
            )
            if ok:
                if strategy is None:
                    self._mgmt_strategy = "ext_raw"
                    _LOGGER.info(
                        "MGMT advertising active on %s: strategy=ext_raw interval=20ms tx_power=%sdBm",
                        self.adapter_mac,
                        self._mgmt_tx_power,
                    )
            else:
                if strategy is not None:
                    self._mgmt_strategy = None
                _LOGGER.debug("MGMT ext_raw failed (%s), probing fallback", err)

        if self._mgmt_strategy is None:
            # Try managed flags (stripped 02 01 1A) with configured tx_power, then default tx_power=127
            for tx_pwr in (DEFAULT_ADV_TX_POWER_DBM, 127):
                for managed in (False, True):
                    if tx_pwr == DEFAULT_ADV_TX_POWER_DBM and not managed:
                        continue  # already tried above
                    ok, _ = await self._try_ext_mgmt(dev_id, ad_data, managed_flags=managed, tx_power=tx_pwr)
                    if ok:
                        self._mgmt_strategy = "ext_managed" if managed else "ext_raw"
                        self._mgmt_tx_power = tx_pwr
                        _LOGGER.info(
                            "MGMT advertising active on %s: strategy=%s interval=20ms tx_power=%s",
                            self.adapter_mac,
                            self._mgmt_strategy,
                            tx_pwr,
                        )
                        break
                if self._mgmt_strategy is not None:
                    break

        if self._mgmt_strategy == "ext_managed" and strategy == "ext_managed":
            ok, err = await self._try_ext_mgmt(
                dev_id, ad_data, managed_flags=True, tx_power=self._mgmt_tx_power
            )
            if not ok:
                raise TransmitterError(f"MGMT ext_managed failed ({err})")

        if self._mgmt_strategy in (None, "legacy_mgmt"):
            # Final fallback to legacy MGMT_OP_ADD_ADVERTISING (0x003E) with connectable flag
            payload = (
                struct.pack("<BIHHBB", self.ADV_INSTANCE, MGMT_ADV_FLAG_CONNECTABLE, 0, 0, len(ad_data), 0)
                + ad_data
            )
            status, _ = await self._mgmt.send_cmd(dev_id, MGMT_OP_ADD_ADVERTISING, payload)
            if status != 0:
                await self._mgmt.send_cmd(dev_id, MGMT_OP_REMOVE_ADVERTISING, bytes((self.ADV_INSTANCE,)))
                status, _ = await self._mgmt.send_cmd(dev_id, MGMT_OP_ADD_ADVERTISING, payload)
                if status != 0:
                    raise TransmitterError(f"MGMT_OP_ADD_ADVERTISING failed with status 0x{status:02X}")
            if self._mgmt_strategy is None:
                self._mgmt_strategy = "legacy_mgmt"
                _LOGGER.warning(
                    "Using legacy MGMT 0x003E fallback on %s (0x0054/0x0055 rejected)",
                    self.adapter_mac,
                )

        try:
            await asyncio.sleep(duration_s)
        finally:
            with contextlib.suppress(Exception):
                await self._mgmt.send_cmd(dev_id, MGMT_OP_REMOVE_ADVERTISING, bytes((self.ADV_INSTANCE,)))
            await asyncio.sleep(0.03)

    async def _send_legacy_hci(self, dev_id: int, ad_data: bytes, duration_s: float) -> None:
        if self._hci is None:
            self._hci = _LegacyHciClient(dev_id)
            await self._hci.open()

        padded = ad_data + bytes(31 - len(ad_data))
        await self._hci.send_le_cmd(OCF_LE_SET_ADVERTISE_ENABLE, bytes((0x00,)))

        # 0x0020 * 0.625ms = 20ms interval, ADV_IND (0x00), all channels (0x07)
        params = struct.pack("<HHBBB6sBB", 0x0020, 0x0020, 0x00, 0x00, 0x00, b"\x00" * 6, 0x07, 0x00)
        st_p = await self._hci.send_le_cmd(OCF_LE_SET_ADVERTISING_PARAMETERS, params)
        st_d = await self._hci.send_le_cmd(OCF_LE_SET_ADVERTISING_DATA, bytes((len(ad_data),)) + padded)
        st_e = await self._hci.send_le_cmd(OCF_LE_SET_ADVERTISE_ENABLE, bytes((0x01,)))
        if st_p != HCI_SUCCESS or st_d != HCI_SUCCESS or st_e != HCI_SUCCESS:
            with contextlib.suppress(Exception):
                await self._hci.send_le_cmd(OCF_LE_SET_ADVERTISE_ENABLE, bytes((0x00,)))
            raise TransmitterError(
                f"Legacy HCI advertising failed (param=0x{st_p:02X}, data=0x{st_d:02X}, enable=0x{st_e:02X}); "
                "consider switching transport_mode to 'mgmt'"
            )
        try:
            await asyncio.sleep(duration_s)
        finally:
            with contextlib.suppress(Exception):
                await self._hci.send_le_cmd(OCF_LE_SET_ADVERTISE_ENABLE, bytes((0x00,)))


class EsphomeBleTransmitter(_BaseQueuedTransmitter):
    """Transmitter that forwards raw BLE advertising frames to an ESPHome service."""

    def __init__(self, hass: Any, service_name: str) -> None:
        super().__init__()
        self._hass = hass
        self.service_name = service_name.removeprefix("esphome.").strip()

    def acquire(self) -> None:
        """Start the background transmission worker."""
        self._start_worker()

    async def release(self) -> None:
        """Stop the background transmission worker and cancel queued jobs."""
        await self._stop_worker()

    def _log_job_error(self, exc: Exception) -> None:
        _LOGGER.warning("ESPHome BLE transmission failed via esphome.%s: %s", self.service_name, exc)

    async def _execute_job(self, job: _QueuedTransmission) -> None:
        if not self.service_name:
            raise TransmitterError("ESPHome service name is empty")

        if len(job.ad_packets) == 1:
            dur_ms = max(150, job.repeats * job.step_duration_ms)
            await self._call_service(job.ad_packets[0], dur_ms)
            return

        dur_ms = max(50, job.step_duration_ms)
        for rep in range(max(1, job.repeats)):
            for pkt in job.ad_packets:
                if rep > 0 and self._preempt_active:
                    return
                await self._call_service(pkt, dur_ms)

    async def _call_service(self, ad_data: bytes, duration_ms: int) -> None:
        if len(ad_data) > 31:
            raise TransmitterError(f"AD payload exceeds 31 bytes ({len(ad_data)})")
        raw_hex = ad_data.hex().upper()
        _LOGGER.info(
            "TX via esphome.%s: %s (%dms)",
            self.service_name,
            raw_hex,
            duration_ms,
        )
        self._tx_log.append(
            {
                "time": datetime.now(timezone.utc).isoformat(),
                "transport": "esphome",
                "strategy": self.service_name,
                "hex": raw_hex,
                "duration_s": round(duration_ms / 1000.0, 3),
            }
        )
        await self._hass.services.async_call(
            "esphome",
            self.service_name,
            {"raw_hex": raw_hex, "duration_ms": duration_ms},
            blocking=True,
        )
        # Wait for the ESPHome node to finish advertising (plus 15ms raw-config + 25ms stop margin)
        await asyncio.sleep((duration_ms / 1000.0) + 0.04)
