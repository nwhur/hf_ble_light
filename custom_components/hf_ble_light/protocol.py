"""Protocol encoder/decoder reverse-engineered from com.hf.ble_light v2.4.6."""

from __future__ import annotations

from dataclasses import dataclass
import random
import struct

from .const import (
    PROTO_EC,
    PROTO_HF,
    PROTO_HF_DELI16,
    PROTO_HF_FTD,
    PROTO_HF_V0,
)

# XTEA key & encrypted seed from com.hf.liblight.d and com.hf.liblight.b.b
_XTEA_KEY = b"!hIflIngCypcal@#"
_XTEA_DELTA = 0x9E3779B9
_MATRIX_SEED = bytes(
    [x & 0xFF for x in (82, -22, 115, -1, 73, 96, -65, 86, 66, 5, 7, -24, -45, -89, -71, -99)]
)

# 23-byte XOR table from com.hf.liblight.b.a (EC protocol)
_EC_XOR_TABLE = bytes(
    [
        x & 0xFF
        for x in (
            70, -23, -85, -48, -98, 83, 51, -40, -70, -104, 8, 36,
            -53, 59, -4, 113, -93, -12, 85, 104, -49, -87, 25,
        )
    ]
)

# Command IDs (b2) from com.hf.liblight.a -> (hf_ctrl_code, ftd_ctrl_code, deli26_ctrl_code)
CMD_PAIR = 1
CMD_OFF = 2
CMD_ON = 3
CMD_COLOR_TEMP = 11
CMD_BRIGHTNESS = 12
CMD_RGB = 13
CMD_BRIGHTNESS_50 = 18
CMD_BRIGHTNESS_100 = 19
CMD_WARM_FULL = 21
CMD_COLD_FULL = 22
CMD_NEUTRAL_FULL = 23
CMD_NIGHT_LIGHT = 24
CMD_MAIN_LIGHT = 25
CMD_TIMER = 26
CMD_CT_PRESET = 27
CMD_UNPAIR = 92

_HF_CTRL_CODES: dict[tuple[int, int], int] = {
    (CMD_PAIR, 1): 0xB4,
    (CMD_OFF, 1): 0xB2,
    (CMD_ON, 1): 0xB3,
    (CMD_COLOR_TEMP, 1): 0xB7,
    (CMD_BRIGHTNESS, 1): 0xB5,
    (CMD_RGB, 1): 0xCA,
    (CMD_BRIGHTNESS_50, 1): 0xB5,
    (CMD_BRIGHTNESS_100, 1): 0xB5,
    (CMD_WARM_FULL, 1): 0xA3,
    (CMD_COLD_FULL, 1): 0xA2,
    (CMD_NEUTRAL_FULL, 1): 0xA4,
    (CMD_NIGHT_LIGHT, 1): 0xA1,
    (CMD_MAIN_LIGHT, 1): 0xA6,
    (CMD_MAIN_LIGHT, 2): 0xA6,
    (CMD_TIMER, 1): 0xA5,
    (CMD_TIMER, 2): 0xA9,
    (CMD_CT_PRESET, 1): 0xA7,
    (CMD_CT_PRESET, 2): 0xA7,
    (CMD_CT_PRESET, 3): 0xA7,
    (CMD_UNPAIR, 1): 0xB0,
}

_FTD_CTRL_CODES: dict[tuple[int, int], int] = {
    (CMD_PAIR, 1): 0x28,
    (CMD_OFF, 1): 0x11,
    (CMD_ON, 1): 0x10,
    (CMD_COLOR_TEMP, 1): 0x21,
    (CMD_BRIGHTNESS, 1): 0x21,
    (CMD_BRIGHTNESS_50, 1): 0x21,
    (CMD_BRIGHTNESS_100, 1): 0x21,
    (CMD_WARM_FULL, 1): 0x21,
    (CMD_COLD_FULL, 1): 0x21,
    (CMD_NEUTRAL_FULL, 1): 0x21,
    (CMD_NIGHT_LIGHT, 1): 0x23,
    (CMD_MAIN_LIGHT, 1): 0x12,
    (CMD_MAIN_LIGHT, 2): 0x13,
    (CMD_CT_PRESET, 1): 0x21,
    (CMD_CT_PRESET, 2): 0x21,
    (CMD_CT_PRESET, 3): 0x21,
}


def xtea_decrypt_block(block: bytes, key: bytes = _XTEA_KEY) -> bytes:
    """Decrypt an 8-byte block using the APK's XTEA implementation (com.hf.liblight.d)."""
    v0, v1 = struct.unpack("<II", block)
    k0, k1, k2, k3 = struct.unpack("<4I", key)
    sum_val = (_XTEA_DELTA * 32) & 0xFFFFFFFF
    for _ in range(32):
        v1 = (v1 - ((((v0 << 4) + k2) ^ (v0 + sum_val)) ^ ((v0 >> 5) + k3))) & 0xFFFFFFFF
        v0 = (v0 - ((((v1 << 4) + k0) ^ (v1 + sum_val)) ^ ((v1 >> 5) + k1))) & 0xFFFFFFFF
        sum_val = (sum_val - _XTEA_DELTA) & 0xFFFFFFFF
    return struct.pack("<II", v0, v1)


MATRIX_TABLE: bytes = xtea_decrypt_block(_MATRIX_SEED[:8]) + xtea_decrypt_block(_MATRIX_SEED[8:])


def crc16_ccitt_zero(data: bytes, init: int = 0) -> int:
    """Compute CRC-16/CCITT (poly 0x1021) matching com.hf.liblight.b.a."""
    crc = init & 0xFFFF
    for byte in data:
        sbyte = byte - 256 if byte >= 128 else byte
        crc ^= sbyte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = (crc << 1) ^ 0x1021
            else:
                crc <<= 1
        crc &= 0xFFFF
    return crc


def reverse_bits(byte_val: int) -> int:
    """Reverse bits in a single byte (com.hf.liblight.b.a(byte))."""
    res = 0
    for bit in range(8):
        if byte_val & (1 << (7 - bit)):
            res |= 1 << bit
    return res


def ble_whiten_apk(buf: bytearray, length: int, channel: int) -> None:
    """In-place BLE LFSR whitening matching com.hf.liblight.b.a(byte[], int, int)."""
    lfsr = (
        ((channel & 2) << 4)
        | ((channel & 1) << 6)
        | ((channel & 32) >> 4)
        | 1
        | ((channel & 16) >> 2)
        | (channel & 8)
        | ((channel & 4) << 2)
    ) & 0xFF
    for i in range(length):
        out_byte = 0
        for bit in range(8):
            cur = lfsr & 0xFF
            out_byte |= ((((cur & 64) >> 6) << bit) ^ (buf[i] & 0xFF)) & (1 << bit)
            shifted = cur << 1
            carry = (shifted >> 7) & 1
            masked = (shifted & 0xFE) | carry
            lfsr = (masked & 0xEF) | (((carry << 4) ^ masked) & 16)
        buf[i] = out_byte & 0xFF


def _apply_matrix(buf: bytearray, start: int, length: int, seed: int) -> None:
    """In-place matrix obfuscation matching com.hf.liblight.b.b.a(byte[], int, int, int)."""
    b2 = buf[start + 1]
    pivot = MATRIX_TABLE[((b2 >> 4) & 0x0F) ^ (b2 & 0x0F)]
    for i in range(length):
        buf[start + i] = ((buf[start + i] ^ pivot) + MATRIX_TABLE[(i + seed) & 0x0F]) & 0xFF


def _unapply_matrix(buf: bytes, seed: int) -> bytearray | None:
    """Invert _apply_matrix using the known 0xFF prefix at index 0."""
    # Reverse assumes buf[0] before encryption was 0xFF (true for both inner[9:14] and full[0:16])
    pivot = ((buf[0] - MATRIX_TABLE[seed & 0x0F]) & 0xFF) ^ 0xFF
    out = bytearray(len(buf))
    for i, val in enumerate(buf):
        out[i] = ((val - MATRIX_TABLE[(i + seed) & 0x0F]) & 0xFF) ^ pivot
    expected_pivot = MATRIX_TABLE[((out[1] >> 4) & 0x0F) ^ (out[1] & 0x0F)]
    if pivot != expected_pivot:
        return None
    return out


def generate_random_device_id() -> int:
    """Generate a random 16-bit device ID with low nibble of byte 1 cleared (APK convention)."""
    low_byte = random.randint(1, 255)
    high_nibble = random.randint(1, 15)
    return (high_nibble << 12) | low_byte


def normalize_group(group: int) -> int:
    """Normalize group index matching MsgManager.msgPacker (1..15 else 255)."""
    return group if 1 <= group <= 15 else 255


def _resolve_hf_params(cmd: int, sub: int, params: bytes) -> bytes:
    """Map logical command + 3-byte input params to HF ctrlPara[0..2]."""
    p0, p1, p2 = params[0], params[1], params[2]
    if cmd == CMD_PAIR:
        return bytes([0xAA, 0x66, 0x55])
    if cmd in (CMD_COLOR_TEMP, CMD_BRIGHTNESS, CMD_RGB, CMD_TIMER, CMD_UNPAIR, CMD_ON, CMD_OFF):
        return bytes([p0, p1, p2])
    if cmd == CMD_BRIGHTNESS_50:
        return bytes([p0, 0x01, 0xF4])
    if cmd == CMD_BRIGHTNESS_100:
        return bytes([p0, 0x03, 0xE8])
    if cmd == CMD_WARM_FULL:
        return bytes([0x00, 0xFA, 0x00])
    if cmd == CMD_COLD_FULL:
        return bytes([0xFA, 0x00, 0x00])
    if cmd == CMD_NEUTRAL_FULL:
        return bytes([0xFA, 0xFA, 0x00])
    if cmd == CMD_NIGHT_LIGHT:
        return bytes([0x19, 0x19, 0x00])
    if cmd in (CMD_MAIN_LIGHT, CMD_CT_PRESET):
        return bytes([sub & 0xFF, p1, p2])
    return bytes([p0, p1, p2])


def _resolve_ftd_params(cmd: int, sub: int, params: bytes) -> bytes:
    """Map logical command + 3-byte input params to FTD ctrlPara[0..2]."""
    p0, p1, p2 = params[0], params[1], params[2]
    if cmd == CMD_PAIR:
        return bytes([p0, 0x00, 0x00])
    if cmd == CMD_COLOR_TEMP:
        val = (((p1 << 8) + p2) << 8) // 1000
        if val >= 256:
            val = 255
        return bytes([val, 255 - val, 64])
    if cmd == CMD_BRIGHTNESS:
        val = (((p1 << 8) + p2) << 8) // 1000
        val = 255 if val >= 256 else val
        return bytes([val, val, 0])
    if cmd == CMD_BRIGHTNESS_50:
        return bytes([127, 127, 0])
    if cmd == CMD_BRIGHTNESS_100:
        return bytes([250, 250, 0])
    if cmd == CMD_CT_PRESET:
        if sub == 1:
            return bytes([0xFF, 0x00, 64])
        if sub == 2:
            return bytes([0x00, 0xFF, 64])
        return bytes([0xFF, 0xFF, 64])
    return _resolve_hf_params(cmd, sub, params)


def _ec_parity(b1: int, b2: int) -> int:
    """Parity byte calculation from com.hf.liblight.b.a.a(byte, byte)."""
    res = 0
    for shift in range(4):
        if b1 & (1 << shift):
            res ^= 1
        if b1 & (1 << (shift + 4)):
            res ^= 2
        if b2 & (1 << shift):
            res ^= 4
        if b2 & (1 << (shift + 4)):
            res ^= 8
        if (b1 & (1 << shift)) != 0:
            res ^= 1 << (shift + 4)
        if (b1 & (1 << (shift + 4))) != 0:
            res ^= 1 << (shift + 4)
        if (b2 & (1 << shift)) != 0:
            res ^= 1 << (shift + 4)
        if (b2 & (1 << (shift + 4))) != 0:
            res ^= 1 << (shift + 4)
    return res & 0xFF


def encode_hf(
    device_id: int,
    group: int,
    seq: int,
    ctrl_code: int,
    para: bytes,
    rand_byte: int | None = None,
) -> bytes:
    """Build 26-byte HF ('HFKJ') payload (com.hf.liblight.b.b.a)."""
    uid = (device_id & 0xFFFFFFFF).to_bytes(4, "little")
    rb = random.randint(0, 254) if rand_byte is None else (rand_byte & 0xFF)
    seq_b = seq & 0xFF
    grp_b = group & 0xFF
    ctrl_b = ctrl_code & 0xFF

    buf = bytearray(
        [
            0xFF,
            rb,
            seq_b,
            uid[0],
            uid[1],
            uid[2],
            uid[3],
            ctrl_b,
            grp_b,
            0xFF,
            seq_b,
            para[0],
            para[1],
            para[2],
            0x00,
            0x00,
        ]
    )
    if ctrl_b != 0xB4:
        _apply_matrix(buf, 9, 5, 0xAA)
    else:
        buf[11] = 0xAA

    crc = crc16_ccitt_zero(bytes(buf[:13]), 0)
    buf[14] = crc & 0xFF
    buf[15] = (crc >> 8) & 0xFF
    _apply_matrix(buf, 0, 16, 86)

    return b"HFKJ" + bytes(buf) + bytes((0x10, 0x11, 0x12, 0x13, 0x14, 0x15))


def encode_v0(device_id: int, group: int, seq: int, ctrl_code: int, para: bytes) -> bytes:
    """Build 10-byte V0 payload (com.hf.liblight.b.c.a)."""
    uid = (device_id & 0xFFFF).to_bytes(2, "little")
    buf = bytearray(
        [
            0x55,
            group & 0xFF,
            seq & 0xFF,
            uid[0],
            uid[1] & 0xF0,
            ctrl_code & 0xFF,
            para[0],
            para[1],
            para[2],
            0x00,
        ]
    )
    buf[9] = sum(buf[:9]) & 0xFF
    return bytes(buf)


def encode_deli16(
    device_id: int,
    group: int,
    seq: int,
    ctrl_code: int,
    para: bytes,
) -> bytes:
    """Build 26-byte Deli16 payload (com.hf.liblight.b.a)."""
    uid = (device_id & 0xFFFF).to_bytes(2, "little")
    uid0 = uid[0]
    uid1 = uid[1] & 0xF0
    p0, p1, p2 = para[0], para[1], para[2]
    if ctrl_code == 0xB4:
        p0, p1, p2 = 0, 0, 0
    seq_b = seq & 0xFF
    grp_b = group & 0xFF
    ctrl_b = ctrl_code & 0xFF

    xored = bytes(
        [
            seq_b ^ uid0,
            seq_b ^ p0,
            grp_b ^ seq_b,
            seq_b ^ p1,
            seq_b ^ ctrl_b,
            (uid1 ^ p2) ^ seq_b,
            p2 ^ uid0,
            p0 ^ seq_b,
        ]
    )
    prefix = bytes((0xCC, 0x55, 0xAA))
    crc = 0xFFFF
    for b in prefix:
        sbyte = b - 256 if b >= 128 else b
        crc = (crc ^ (sbyte << 8)) & 0xFFFF
        for _ in range(8):
            crc = (((crc << 1) ^ 0x1021) if (crc & 0x8000) else (crc << 1)) & 0xFFFF
    for b in xored:
        crc ^= (reverse_bits(b) << 8) & 0xFFFF
        for _ in range(8):
            crc = (((crc << 1) ^ 0x1021) if (crc & 0x8000) else (crc << 1)) & 0xFFFF
    crc_inv = 0xFFFF ^ (((reverse_bits(crc & 0xFF) << 8) & 0xFF00) | (reverse_bits((crc >> 8) & 0xFF) & 0xFF))

    frame = bytearray(29)
    frame[13] = reverse_bits(113)
    frame[14] = reverse_bits(15)
    frame[15] = reverse_bits(85)
    for i in range(3):
        frame[16 + i] = reverse_bits(prefix[i])
    frame[19:27] = xored
    frame[27] = crc_inv & 0xFF
    frame[28] = (crc_inv >> 8) & 0xFF

    sub = bytearray(frame[16:29])
    ble_whiten_apk(sub, 13, 63)
    frame[16:29] = sub
    ble_whiten_apk(frame, 29, 37)

    return bytes(frame[13:29]) + bytes(range(16, 26))


def encode_ftd(
    device_id: int,
    group: int,
    seq: int,
    ctrl_code: int,
    para: bytes,
    rand_val: int | None = None,
) -> bytes:
    """Build 26-byte FTD payload (com.hf.liblight.b.b)."""
    uid = (device_id & 0xFFFF).to_bytes(2, "little")
    grp = 0 if group == 255 else (group & 0x0F)
    r = random.randint(0, 65534) if rand_val is None else (rand_val & 0xFFFF)
    r_inv = r ^ 0xFFFF

    inner = bytearray(24)
    inner[0:8] = bytes((0xAA, 0x98, 0x43, 0xAF, 0x0B, 0x46, 0x46, 0x46))
    inner[8] = ctrl_code & 0xFF
    inner[9] = uid[0]
    inner[10] = (uid[1] & 0xF0) | grp
    inner[11] = para[0]
    inner[12] = para[1]
    inner[13] = 0x81 if ctrl_code == 40 else 0x00
    inner[14] = seq & 0xFF
    inner[15] = para[2]
    inner[16] = r_inv & 0xFF
    inner[17] = r & 0xFF
    inner[18] = (r >> 8) & 0xFF
    inner[19] = r & 0xFF

    c1 = crc16_ccitt_zero(bytes(inner[8:20]), r_inv)
    inner[20] = (c1 >> 8) & 0xFF
    inner[21] = c1 & 0xFF
    c2_init = crc16_ccitt_zero(bytes(inner[1:6]), 0xFFFF)
    c2 = crc16_ccitt_zero(bytes(inner[8:22]), c2_init)
    inner[22] = (c2 >> 8) & 0xFF
    inner[23] = c2 & 0xFF

    pkt = bytearray([reverse_bits(b) for b in (bytes((0, 0)) + bytes(inner))])
    ble_in = bytearray(39)
    ble_in[13:39] = pkt
    ble_whiten_apk(ble_in, 39, 37)
    return bytes(ble_in[13:39])


def encode_ec(device_id: int, group: int, seq: int, ctrl_code: int, para: bytes) -> bytes:
    """Build 26-byte EC payload (com.hf.liblight.b.a.a)."""
    uid = (device_id & 0xFFFF).to_bytes(2, "little")
    grp = 0 if group == 255 else (group & 0x0F)
    ctrl_b = ctrl_code & 0xFF
    seq_b = seq & 0xFF

    buf = bytearray(23)
    buf[0] = 25
    b3 = (ctrl_b & 0xF0) | 2
    buf[1] = b3
    buf[2] = 0xFD
    buf[3] = _ec_parity(b3, 0xFD)

    b4, b5 = uid[0], uid[1] & 0xF0
    buf[4] = b4
    buf[5] = b5
    buf[6] = _ec_parity(b4, b5)

    b6 = 0
    b7 = (grp & 0x0F) | ((ctrl_b << 4) & 0xFF)
    buf[7] = b6
    buf[8] = b7
    buf[9] = _ec_parity(b6, b7)

    buf[10] = seq_b
    buf[11] = ctrl_b
    buf[12] = _ec_parity(seq_b, ctrl_b)

    buf[13] = para[0]
    buf[14] = para[1]
    buf[15] = _ec_parity(para[0], para[1])

    crc = crc16_ccitt_zero(bytes(buf[1:14]), 0)
    b14 = (crc ^ (crc >> 8)) & 0xFF
    buf[16] = para[2]
    buf[17] = b14
    buf[18] = _ec_parity(para[2], b14)

    buf[19] = _ec_parity(buf[3], buf[6])
    buf[20] = _ec_parity(buf[9], buf[12])
    buf[21] = _ec_parity(buf[15], buf[18])
    buf[22] = 16

    for i in range(23):
        buf[i] ^= _EC_XOR_TABLE[i]
    return b"HFK" + bytes(buf)


def build_ad_payload(payload: bytes, flags: int = 0x01) -> bytes:
    """Wrap raw payload (10 or 26 bytes) into BLE Advertising Data matching AdvertiseManager."""
    return bytes((0x02, 0x01, flags & 0xFF, len(payload) + 1, 0x03)) + payload


@dataclass(frozen=True)
class DecodedHFPacket:
    """Decoded HF ('HFKJ') command frame."""

    device_id: int
    group: int
    seq: int
    rand_byte: int
    ctrl_code: int
    para: bytes
    crc: int


def decode_hf(raw_packet: bytes) -> DecodedHFPacket | None:
    """Decode either a 31-byte AD packet (0201xx1B03HFKJ...) or 26-byte HFKJ payload."""
    if (
        len(raw_packet) == 31
        and raw_packet[0] == 0x02
        and raw_packet[1] == 0x01
        and raw_packet[3] == 0x1B
        and raw_packet[4] == 0x03
    ):
        payload = raw_packet[5:]
    elif len(raw_packet) == 26:
        payload = raw_packet
    else:
        return None

    if payload[:4] != b"HFKJ" or payload[20:] != bytes((0x10, 0x11, 0x12, 0x13, 0x14, 0x15)):
        return None

    inner = _unapply_matrix(payload[4:20], 86)
    if inner is None:
        return None

    stored_crc = int.from_bytes(inner[14:16], "little")
    if crc16_ccitt_zero(bytes(inner[:13]), 0) != stored_crc:
        return None

    ctrl_code = inner[7]
    if ctrl_code != 0xB4:
        tail = _unapply_matrix(bytes(inner[9:14]), 0xAA)
        if tail is None:
            return None
        inner = bytearray(inner[:9]) + tail + inner[14:]

    if inner[0] != 0xFF or inner[9] != 0xFF or inner[2] != inner[10]:
        return None

    return DecodedHFPacket(
        device_id=int.from_bytes(inner[3:7], "little"),
        group=inner[8],
        seq=inner[2],
        rand_byte=inner[1],
        ctrl_code=ctrl_code,
        para=bytes(inner[11:14]),
        crc=stored_crc,
    )


class HfProtocolSession:
    """Stateful command packer mirroring com.hf.liblight.MsgManager per light device."""

    def __init__(
        self,
        device_id: int,
        group: int = 1,
        protocol_mode: str = PROTO_HF_DELI16,
        initial_seq: int | None = None,
    ) -> None:
        self.device_id = device_id
        self.group = normalize_group(group)
        self.protocol_mode = protocol_mode
        self._seq = random.randint(1, 254) if initial_seq is None else (initial_seq & 0xFF)

    def next_seq(self) -> int:
        """Increment and return packet sequence counter (0..255)."""
        seq = self._seq
        self._seq = (self._seq + 1) & 0xFF
        return seq

    def pack_command(self, cmd: int, sub: int = 1, params: bytes = b"\x00\x00\x00") -> list[bytes]:
        """Build BLE Advertising Data packet(s) for a command."""
        seq = self.next_seq()
        hf_ctrl = _HF_CTRL_CODES.get((cmd, sub))
        if hf_ctrl is None:
            raise ValueError(f"Unsupported command ({cmd}, {sub})")

        hf_para = _resolve_hf_params(cmd, sub, params)
        raw_packets: list[bytes] = []

        if self.protocol_mode == PROTO_EC:
            raw_packets.append(encode_ec(self.device_id, self.group, seq, hf_ctrl, hf_para))
        else:
            raw_packets.append(encode_hf(self.device_id, self.group, seq, hf_ctrl, hf_para))
            if self.protocol_mode == PROTO_HF_V0:
                raw_packets.append(encode_v0(self.device_id, self.group, seq, hf_ctrl, hf_para))
            elif self.protocol_mode == PROTO_HF_DELI16:
                raw_packets.append(encode_deli16(self.device_id, self.group, seq, hf_ctrl, hf_para))
            elif self.protocol_mode == PROTO_HF_FTD:
                ftd_ctrl = _FTD_CTRL_CODES.get((cmd, sub))
                if ftd_ctrl is not None:
                    ftd_para = _resolve_ftd_params(cmd, sub, params)
                    raw_packets.append(encode_ftd(self.device_id, self.group, seq, ftd_ctrl, ftd_para))

        return [build_ad_payload(pkt) for pkt in raw_packets]

    def pack_pair(self) -> list[bytes]:
        return self.pack_command(CMD_PAIR, 1)

    def pack_unpair(self) -> list[bytes]:
        return self.pack_command(CMD_UNPAIR, 1)

    def pack_power(self, on: bool) -> list[bytes]:
        return self.pack_command(CMD_ON if on else CMD_OFF, 1)

    def pack_brightness(self, ratio_0_to_1: float) -> list[bytes]:
        scaled = max(0, min(1000, round(ratio_0_to_1 * 1000)))
        return self.pack_command(CMD_BRIGHTNESS, 1, bytes((0, (scaled >> 8) & 0xFF, scaled & 0xFF)))

    def pack_color_temp(self, ct_ratio_0_to_1: float) -> list[bytes]:
        """Pack color temperature (0.0 = warmest/lowest K, 1.0 = coldest/highest K)."""
        scaled = max(0, min(1000, round(ct_ratio_0_to_1 * 1000)))
        return self.pack_command(CMD_COLOR_TEMP, 1, bytes((0, (scaled >> 8) & 0xFF, scaled & 0xFF)))

    def pack_night_light(self) -> list[bytes]:
        return self.pack_command(CMD_NIGHT_LIGHT, 1)

    def pack_cold_full(self) -> list[bytes]:
        return self.pack_command(CMD_COLD_FULL, 1)

    def pack_warm_full(self) -> list[bytes]:
        return self.pack_command(CMD_WARM_FULL, 1)

    def pack_neutral_full(self) -> list[bytes]:
        return self.pack_command(CMD_NEUTRAL_FULL, 1)
