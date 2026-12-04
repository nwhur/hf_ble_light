"""Unit tests for HF BLE Light protocol encoders and decoders."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import types
import unittest


def _load_protocol_module():
    """Load const.py and protocol.py without requiring homeassistant package locally."""
    if "homeassistant" not in sys.modules:
        ha_mod = types.ModuleType("homeassistant")
        ha_const = types.ModuleType("homeassistant.const")

        class _Platform:
            LIGHT = "light"
            BUTTON = "button"

        ha_const.Platform = _Platform
        sys.modules["homeassistant"] = ha_mod
        sys.modules["homeassistant.const"] = ha_const

    pkg_dir = Path(__file__).resolve().parents[1] / "custom_components" / "hf_ble_light"
    pkg_name = "hf_ble_light_testpkg"

    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [str(pkg_dir)]
    sys.modules[pkg_name] = pkg

    const_spec = importlib.util.spec_from_file_location(f"{pkg_name}.const", pkg_dir / "const.py")
    assert const_spec and const_spec.loader
    const_mod = importlib.util.module_from_spec(const_spec)
    sys.modules[f"{pkg_name}.const"] = const_mod
    const_spec.loader.exec_module(const_mod)

    proto_spec = importlib.util.spec_from_file_location(f"{pkg_name}.protocol", pkg_dir / "protocol.py")
    assert proto_spec and proto_spec.loader
    proto_mod = importlib.util.module_from_spec(proto_spec)
    sys.modules[f"{pkg_name}.protocol"] = proto_mod
    proto_spec.loader.exec_module(proto_mod)

    tx_spec = importlib.util.spec_from_file_location(f"{pkg_name}.transmitter", pkg_dir / "transmitter.py")
    assert tx_spec and tx_spec.loader
    tx_mod = importlib.util.module_from_spec(tx_spec)
    sys.modules[f"{pkg_name}.transmitter"] = tx_mod
    tx_spec.loader.exec_module(tx_mod)

    return const_mod, proto_mod, tx_mod


const, proto, tx = _load_protocol_module()


class TestHfProtocol(unittest.TestCase):
    """Verify exact byte compatibility with com.hf.ble_light APK."""

    SAMPLE_HF_PACKET_HEX = "02011A1B0348464B4AFFB034CB7DD4FE5BB2A4B6F6FC59D962101112131415"

    def test_xtea_matrix_table(self) -> None:
        self.assertEqual(proto.MATRIX_TABLE, bytes.fromhex("1d041120987528460baf43acd6be898e"))

    def test_decode_synthetic_hf_packet(self) -> None:
        raw = bytes.fromhex(self.SAMPLE_HF_PACKET_HEX)
        decoded = proto.decode_hf(raw)
        self.assertIsNotNone(decoded)
        assert decoded is not None
        self.assertEqual(decoded.device_id, 0x1234)
        self.assertEqual(decoded.group, 1)
        self.assertEqual(decoded.seq, 1)
        self.assertEqual(decoded.rand_byte, 0x42)
        self.assertEqual(decoded.ctrl_code, 0xB5)
        self.assertEqual(decoded.para, bytes.fromhex("00018c"))
        self.assertEqual(decoded.crc, 0xC569)

    def test_encode_matches_sample_hf_packet_byte_for_byte(self) -> None:
        payload = proto.encode_hf(
            device_id=0x1234,
            group=1,
            seq=1,
            ctrl_code=0xB5,
            para=bytes.fromhex("00018c"),
            rand_byte=0x42,
        )
        ad_packet = proto.build_ad_payload(payload, flags=0x1A)
        self.assertEqual(ad_packet.hex().upper(), self.SAMPLE_HF_PACKET_HEX)

    def test_encode_matches_synthetic_hf_and_deli16_packets_byte_for_byte(self) -> None:
        synth_hf_on = "0201011B0348464B4A074734C375CCF651AA418FA95E380591101112131415"
        synth_deli_on = "0201011B03F90849B2CE2CBA36669D0413D930BC3B10111213141516171819"
        synth_deli_off = "0201011B03F90849B2CE2CB935659E0610D9333AEC10111213141516171819"

        decoded = proto.decode_hf(bytes.fromhex(synth_hf_on))
        self.assertIsNotNone(decoded)
        assert decoded is not None
        self.assertEqual((decoded.device_id, decoded.group, decoded.seq, decoded.ctrl_code), (0x1234, 1, 9, 0xB3))

        hf_pkt = proto.build_ad_payload(
            proto.encode_hf(0x1234, 1, 9, 0xB3, b"\x00\x00\x00", rand_byte=decoded.rand_byte)
        )
        deli_on_pkt = proto.build_ad_payload(proto.encode_deli16(0x1234, 1, 9, 0xB3, b"\x00\x00\x00"))
        deli_off_pkt = proto.build_ad_payload(proto.encode_deli16(0x1234, 1, 10, 0xB2, b"\x00\x00\x00"))

        self.assertEqual(hf_pkt.hex().upper(), synth_hf_on)
        self.assertEqual(deli_on_pkt.hex().upper(), synth_deli_on)
        self.assertEqual(deli_off_pkt.hex().upper(), synth_deli_off)

    def test_hf_roundtrip_all_commands(self) -> None:
        cases = [
            (0xB4, bytes.fromhex("aa6655")),
            (0xB0, bytes.fromhex("000000")),
            (0xB3, bytes.fromhex("000000")),
            (0xB2, bytes.fromhex("000000")),
            (0xB5, bytes.fromhex("0003e8")),
            (0xB7, bytes.fromhex("0001f4")),
            (0xA1, bytes.fromhex("191900")),
            (0xA2, bytes.fromhex("fa0000")),
            (0xA3, bytes.fromhex("00fa00")),
            (0xA4, bytes.fromhex("fafa00")),
        ]
        for idx, (ctrl, para) in enumerate(cases):
            pkt = proto.build_ad_payload(
                proto.encode_hf(device_id=0x1234, group=1, seq=idx, ctrl_code=ctrl, para=para, rand_byte=0x42)
            )
            self.assertEqual(len(pkt), 31)
            decoded = proto.decode_hf(pkt)
            self.assertIsNotNone(decoded, msg=f"Failed roundtrip for ctrl=0x{ctrl:02X}")
            assert decoded is not None
            self.assertEqual(decoded.device_id, 0x1234)
            self.assertEqual(decoded.group, 1)
            self.assertEqual(decoded.seq, idx)
            self.assertEqual(decoded.ctrl_code, ctrl)
            self.assertEqual(decoded.para, para)

    def test_secondary_encoders_format(self) -> None:
        v0 = proto.encode_v0(0x1234, 1, 7, 0xB3, b"\x00\x00\x00")
        self.assertEqual(len(v0), 10)
        self.assertEqual(v0[0], 0x55)
        self.assertEqual(v0[9], sum(v0[:9]) & 0xFF)

        deli16 = proto.encode_deli16(0x1234, 1, 7, 0xB3, b"\x00\x00\x00")
        self.assertEqual(len(deli16), 26)
        self.assertEqual(deli16[16:], bytes(range(16, 26)))

        ftd = proto.encode_ftd(0x1234, 1, 7, 0x10, b"\x00\x00\x00", rand_val=12345)
        self.assertEqual(len(ftd), 26)

        ec = proto.encode_ec(0x1234, 1, 7, 0xB3, b"\x00\x00\x00")
        self.assertEqual(len(ec), 26)
        self.assertEqual(ec[:3], b"HFK")

    def test_session_modes_and_sequence_counter(self) -> None:
        modes_expected_len = {
            const.PROTO_HF: 1,
            const.PROTO_HF_V0: 2,
            const.PROTO_HF_DELI16: 2,
            const.PROTO_HF_FTD: 2,
            const.PROTO_EC: 1,
        }
        for mode, expected_count in modes_expected_len.items():
            session = proto.HfProtocolSession(device_id=0x1234, group=1, protocol_mode=mode, initial_seq=0)
            p1 = session.pack_power(True)
            p2 = session.pack_brightness(0.5)
            p3 = session.pack_color_temp(0.25)
            self.assertEqual(len(p1), expected_count)
            self.assertEqual(len(p2), expected_count)
            self.assertEqual(len(p3), expected_count)
            if mode != const.PROTO_EC:
                d1 = proto.decode_hf(p1[0])
                d2 = proto.decode_hf(p2[0])
                d3 = proto.decode_hf(p3[0])
                assert d1 and d2 and d3
                self.assertEqual((d1.seq, d2.seq, d3.seq), (0, 1, 2))
                self.assertEqual(d2.para, bytes.fromhex("0001f4"))  # 500
                self.assertEqual(d3.para, bytes.fromhex("0000fa"))  # 250

    def test_mgmt_ext_adv_builders(self) -> None:
        flags = (
            tx.MGMT_ADV_FLAG_CONNECTABLE
            | tx.MGMT_ADV_FLAG_MIN_INTERVAL
            | tx.MGMT_ADV_FLAG_MAX_INTERVAL
            | tx.MGMT_ADV_FLAG_TX_POWER
        )
        params = tx.build_mgmt_ext_adv_params(1, flags, 0x0020, 0x0020, 12)
        self.assertEqual(len(params), 18)
        self.assertEqual(params[0], 1)
        self.assertEqual(int.from_bytes(params[1:5], "little"), flags)
        self.assertEqual(int.from_bytes(params[9:13], "little"), 0x0020)
        self.assertEqual(int.from_bytes(params[13:17], "little"), 0x0020)
        self.assertEqual(params[17], 12)

        raw = bytes.fromhex(self.SAMPLE_HF_PACKET_HEX)
        data_pkt = tx.build_mgmt_ext_adv_data(1, raw)
        self.assertEqual(data_pkt[:3], bytes((1, 31, 0)))
        self.assertEqual(data_pkt[3:], raw)
        stripped = tx._strip_ad_flags(raw)
        self.assertEqual(len(stripped), 28)
        self.assertEqual(stripped[:2], bytes((0x1B, 0x03)))

    def test_esphome_transmitter_calls_service(self) -> None:
        import asyncio

        calls = []

        class _FakeServices:
            async def async_call(self, domain, service, data, blocking=False):
                calls.append((domain, service, data, blocking))

        class _FakeHass:
            services = _FakeServices()

        async def _run() -> None:
            sender = tx.EsphomeBleTransmitter(_FakeHass(), "esphome.ble_proxy_ble_adv_tx")
            self.assertEqual(sender.service_name, "ble_proxy_ble_adv_tx")
            pkt1 = bytes.fromhex(self.SAMPLE_HF_PACKET_HEX)
            try:
                await sender.async_send([pkt1], repeats=2, step_duration_ms=80, transport_mode="esphome")
            finally:
                await sender.release()

        asyncio.run(_run())
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "esphome")
        self.assertEqual(calls[0][1], "ble_proxy_ble_adv_tx")
        self.assertEqual(calls[0][2], {"raw_hex": self.SAMPLE_HF_PACKET_HEX, "duration_ms": 160})
        self.assertTrue(calls[0][3])

    def test_esphome_transmitter_nonblocking_and_coalescing(self) -> None:
        import asyncio
        import time

        calls: list[str] = []

        class _FakeServices:
            async def async_call(self, domain, service, data, blocking=False):
                calls.append(data["raw_hex"])

        class _FakeHass:
            services = _FakeServices()

        pkt_a = proto.build_ad_payload(proto.encode_hf(0x1234, 1, 1, 0xB5, b"\x00\x00\x64", rand_byte=1))
        pkt_b = proto.build_ad_payload(proto.encode_hf(0x1234, 1, 2, 0xB5, b"\x00\x01\xf4", rand_byte=2))
        pkt_c = proto.build_ad_payload(proto.encode_hf(0x1234, 1, 3, 0xB5, b"\x00\x03\xe8", rand_byte=3))

        async def _run() -> float:
            sender = tx.EsphomeBleTransmitter(_FakeHass(), "esphome.ble_proxy_ble_adv_tx")
            try:
                t0 = time.monotonic()
                await sender.async_send(
                    [pkt_a], repeats=1, step_duration_ms=160, transport_mode="esphome", coalesce_key="e1:br", wait=False
                )
                await sender.async_send(
                    [pkt_b], repeats=1, step_duration_ms=160, transport_mode="esphome", coalesce_key="e1:br", wait=False
                )
                await sender.async_send(
                    [pkt_c], repeats=1, step_duration_ms=160, transport_mode="esphome", coalesce_key="e1:br", wait=False
                )
                elapsed = time.monotonic() - t0
                # Allow the background worker to finish executing the coalesced job
                for _ in range(30):
                    if calls:
                        break
                    await asyncio.sleep(0.01)
                return elapsed
            finally:
                await sender.release()

        enqueue_elapsed = asyncio.run(_run())
        self.assertLess(enqueue_elapsed, 0.05)
        self.assertEqual(calls, [pkt_c.hex().upper()])


if __name__ == "__main__":
    unittest.main()
