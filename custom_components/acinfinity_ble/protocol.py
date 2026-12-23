"""AC Infinity BLE protocol helpers.

Pure Python, no Home Assistant imports, so it can be unit tested on its own.
See docs/PROTOCOL.de.md for the background of every constant used here.
"""

from __future__ import annotations

from dataclasses import dataclass, field

MANUFACTURER_ID = 2306  # 0x0902

SERVICE_UUID = "70d51000-2c7f-4e75-ae8a-d758951ce4e0"
WRITE_UUID = "70d51001-2c7f-4e75-ae8a-d758951ce4e0"
NOTIFY_UUID = "70d51002-2c7f-4e75-ae8a-d758951ce4e0"

FRAME_MAGIC = b"\xa5\x00"  # requests use A5 00; responses were seen with A5 1D
FRAME_START = 0xA5
HEADER_LEN = 8  # magic(2) + payload length(2) + sequence(2) + header crc(2)
FRAME_OVERHEAD = 12  # header(8) + reserved(1) + command(1) + body crc(2)

CMD_READ = 0x01
CMD_WRITE = 0x03
# System commands (0x08: factory reset, etc.) are never built.
# This module builds only three writes: the "On" speed block (0x12), see
# build_on_speed_write(), the active mode (0x10) limited to Off, On and
# Schedule, see build_mode_write(), and the schedule times (0x17), see
# build_schedule_write(). WiFi, reset, settings and OTA writes are
# deliberately not implemented.

# Current state of a port: <type hi> <type lo> <level now> 00 00 00. The level
# is what the port outputs right now (0 while off, rising during a sunrise).
# Verified on a CTR89Q: LED port 01 90 09 ... at level 9, fan port 13 ec 06 ...
# while the fan ran at 6. The app reads the same value as "fan" (x12.parseF_TFP).
PARAM_PORT_STATE = 0x03
# Block 0x07 lists every port: <port> <type hi> <type lo> <level now> 00 00 00.
# Type ff ff is an empty port.
PARAM_PORTS = 0x07
PORT_EMPTY = 0xFFFF
# Device types seen on the ports of a CTR89Q (kind used for entity names).
PORT_DEVICE_KINDS: dict[int, str] = {0x0190: "led", 0x13EC: "fan"}
PARAM_MODE = 0x10
PARAM_ON = 0x12
PARAM_SCHEDULE = 0x17
MAX_SPEED = 10

PARAM_END = 0xFF

# Parameter ids read by the app's getModelDataH(): active mode, unknown, unknown.
DEFAULT_READ_IDS: tuple[int, ...] = (0x10, 0x20, 0x04)

DEVICE_TYPES: dict[int, str] = {
    11: "Controller 69 Pro (CTR69P)",
    18: "Controller 69 Pro+ (CTR69Q)",
    20: "Controller AI+ (CTR89Q)",
    21: "Controller Outlet AI (AC-ADA4)",
    22: "Controller Outlet AI+ (AC-ADA8)",
}

PORT_MODES: dict[int, str] = {
    1: "off",
    2: "on",
    3: "auto",
    4: "timer_to_on",
    5: "timer_to_off",
    6: "cycle",
    7: "schedule",
    8: "vpd",
    9: "co2",
    10: "co2_fan",
    11: "moisture",
    12: "water_temp",
    13: "ph",
    14: "ec_tds",
    15: "water_detect",
    18: "ai",
    19: "ai",
    20: "ai",
    21: "ai_vpd",
}


def crc16(data: bytes) -> bytes:
    """CRC-16/CCITT-FALSE (init 0xFFFF, poly 0x1021), big endian, as in the app."""
    crc = 0xFFFF
    for byte in data:
        crc = (((crc << 8) | (crc >> 8)) & 0xFFFF) ^ byte
        crc ^= (crc & 0xFF) >> 4
        crc ^= (crc << 12) & 0xFFFF
        crc ^= ((crc & 0xFF) << 5) & 0xFFFF
    return bytes(((crc >> 8) & 0xFF, crc & 0xFF))


def build_frame(command: int, payload: bytes, sequence: int) -> bytes:
    """Wrap a payload into a frame (BaseProtocol.a() in the app)."""
    header = FRAME_MAGIC + len(payload).to_bytes(2, "big") + (sequence & 0xFFFF).to_bytes(2, "big")
    header += crc16(header)
    body = bytes((0x00, command & 0xFF)) + payload
    return header + body + crc16(body)


def build_read_request(port: int, ids: tuple[int, ...] | list[int], sequence: int) -> bytes:
    """Build a read request (command 0x01) for the given parameter ids and port."""
    if not 0 <= port <= 0xFE:
        raise ValueError(f"invalid port {port}")
    if not ids or any(not 0 <= i <= 0xFE for i in ids):
        raise ValueError(f"invalid parameter ids {ids}")
    payload = bytes(ids) + bytes((PARAM_END, port))
    return build_frame(CMD_READ, payload, sequence)


def expected_frame_length(buffer: bytes) -> int | None:
    """Total frame length once the header is complete, else None."""
    if len(buffer) < HEADER_LEN:
        return None
    return int.from_bytes(buffer[2:4], "big") + FRAME_OVERHEAD


@dataclass
class Frame:
    """A received frame."""

    sequence: int
    flags: int
    command: int
    payload: bytes
    header_crc_ok: bool
    body_crc_ok: bool
    raw: bytes = field(repr=False)


def parse_frame(raw: bytes) -> Frame:
    """Parse a complete frame, checking both checksums."""
    if not raw or raw[0] != FRAME_START:
        raise ValueError("frame does not start with A5")
    total = expected_frame_length(raw)
    if total is None or len(raw) < total:
        raise ValueError("incomplete frame")
    raw = raw[:total]
    payload_len = total - FRAME_OVERHEAD
    return Frame(
        sequence=int.from_bytes(raw[4:6], "big"),
        flags=raw[1],
        command=raw[9],
        payload=raw[10 : 10 + payload_len],
        header_crc_ok=crc16(raw[0:6]) == raw[6:8],
        body_crc_ok=crc16(raw[8 : 10 + payload_len]) == raw[10 + payload_len : 12 + payload_len],
        raw=raw,
    )


def parse_tlv(payload: bytes, length_bytes: int = 1) -> list[dict]:
    """Split a response payload into <id><len><data> blocks.

    Read responses from a CTR89Q use a 1 byte length (verified); write
    requests in the app use 2 bytes. Stops at the trailing FF <port> marker.
    """
    blocks: list[dict] = []
    i = 0
    head = 1 + length_bytes
    while i + head <= len(payload):
        param_id = payload[i]
        if param_id == PARAM_END:
            break
        length = int.from_bytes(payload[i + 1 : i + head], "big")
        data = payload[i + head : i + head + length]
        if len(data) != length:
            blocks.append({"id": param_id, "length": length, "data": data.hex(" "), "truncated": True})
            break
        block: dict = {"id": param_id, "length": length, "data": data.hex(" ")}
        if param_id == 0x10 and length >= 1:
            block["mode"] = PORT_MODES.get(data[0], f"unknown_{data[0]}")
        if param_id == 0x12 and length >= 1:
            # The app writes and reads the nibbles in opposite order; show both.
            block["on_byte_high_nibble"] = data[0] >> 4
            block["on_byte_low_nibble"] = data[0] & 0x0F
        blocks.append(block)
        i += head + length
    return blocks


@dataclass
class Advertisement:
    """Decoded manufacturer data of an AC Infinity advertisement."""

    mac: str
    type_name: str
    protocol_version: int
    device_type: int
    flags: int
    temperature: float | None
    humidity: float | None
    port_count: int
    raw: bytes


def parse_advertisement(data: bytes) -> Advertisement | None:
    """Decode the 27 byte manufacturer data (id 2306).

    Bytes 14-17 are believed to be temperature and humidity in hundredths,
    which is not verified against a reference yet.
    """
    if len(data) != 27:
        return None
    raw_type = data[12]
    device_type = 10000 + raw_type % 100 if raw_type >= 100 else raw_type
    temperature = int.from_bytes(data[14:16], "big", signed=True) / 100
    humidity = int.from_bytes(data[16:18], "big") / 100
    return Advertisement(
        mac=":".join(f"{b:02X}" for b in data[0:6]),
        type_name=data[6:11].decode("ascii", errors="replace"),
        protocol_version=data[11],
        device_type=device_type,
        flags=data[13],
        temperature=temperature if -40 <= temperature <= 100 else None,
        humidity=humidity if 0 <= humidity <= 100 else None,
        port_count=data[23],
        raw=bytes(data),
    )


def device_type_name(device_type: int) -> str:
    """Human readable model name."""
    return DEVICE_TYPES.get(device_type, f"UIS device type {device_type}")


# --- Status push -----------------------------------------------------------
# While connected, the controller sends a packet starting with 1E FF 02 09
# about once a second. Layout (observed on a CTR89Q, 8 ports):
#   35 byte header | 10 bytes per port | 4 bytes per sensor
#   sensor = <id> <flags> <value hi> <value lo>

STATUS_PREFIX = bytes.fromhex("1eff0209")
STATUS_HEADER_LEN = 35
STATUS_PORT_LEN = 10
STATUS_SENSOR_LEN = 4

# id -> (key, divisor). Ids 1-3 are the external probe, 5-7 the sensor built
# into the controller (checked by placing them in different climates and
# comparing with a reference sensor and the vendor's cloud values).
# 11 is CO2 in ppm and 12 the light level of a CO2/light sensor (matched
# against the vendor app values and a light ramp from 50 % to 100 %).
STATUS_SENSORS: dict[int, tuple[str, int]] = {
    1: ("probe_temperature", 100),
    2: ("probe_humidity", 100),
    3: ("probe_vpd", 100),
    5: ("controller_temperature", 100),
    6: ("controller_humidity", 100),
    7: ("controller_vpd", 100),
    11: ("sensor_11", 1),  # CO2 ppm of an attached CO2/light sensor
    12: ("sensor_12", 10),  # light level of that sensor, 0.1 % steps
}


def is_status_packet(data: bytes) -> bool:
    return data[:4] == STATUS_PREFIX


def parse_status(data: bytes, port_count: int = 8) -> dict[str, float] | None:
    """Return sensor values keyed as in STATUS_SENSORS, or None if the layout does not fit."""
    if not is_status_packet(data):
        return None
    start = STATUS_HEADER_LEN + STATUS_PORT_LEN * port_count
    tail = data[start:]
    if not tail or len(tail) % STATUS_SENSOR_LEN:
        return None
    ids = [tail[i] for i in range(0, len(tail), STATUS_SENSOR_LEN)]
    if ids != sorted(set(ids)):
        return None  # ids must be unique and ascending, otherwise the offset is wrong
    values: dict[str, float] = {}
    for i in range(0, len(tail), STATUS_SENSOR_LEN):
        sensor_id = tail[i]
        raw = int.from_bytes(tail[i + 2 : i + 4], "big")
        if sensor_id in STATUS_SENSORS:
            key, divisor = STATUS_SENSORS[sensor_id]
            values[key] = raw / divisor if divisor != 1 else raw
    return values


# --- The single supported write: "On" speed of a port ------------------------
# H family (CTR89Q, protocol version 13) write block: 12 01 <byte>, where
# byte = (typeOn & 0x0F) | (speed << 4). Verified by reading port 2 (on byte
# 0x41 while the fan ran at speed 4) and by the app's HFamilialResolution.


def on_byte_speed(on_byte: int) -> int:
    return (on_byte >> 4) & 0x0F


def build_on_speed_write(port: int, current_on_byte: int, speed: int, sequence: int) -> bytes:
    """Frame that changes only the speed nibble of the On block of `port`."""
    if not 1 <= port <= 16:
        raise ValueError(f"invalid port {port}")
    if not 0 <= speed <= MAX_SPEED:
        raise ValueError(f"invalid speed {speed}")
    if not 0 <= current_on_byte <= 0xFF:
        raise ValueError(f"invalid on byte {current_on_byte}")
    new_byte = (current_on_byte & 0x0F) | (speed << 4)
    payload = bytes((PARAM_ON, 0x01, new_byte, PARAM_END, port))
    return build_frame(CMD_WRITE, payload, sequence)


# The level a port runs at in the automatic modes (Schedule, also Timer and
# Cycle) is the low nibble of the same byte. Verified on the LED port of a
# CTR89Q: the display showed level 10 in Schedule with on byte 0x5a, and
# changing the level in the vendor app from 10 to 9 turned the byte into 0x59
# and changed nothing else. The high nibble is the level of the On mode.


def on_byte_auto_level(on_byte: int) -> int:
    return on_byte & 0x0F


def build_led_level_write(port: int, level: int, sequence: int) -> bytes:
    """Frame that sets the On level and the automatic-mode level of `port` to the same `level`."""
    if not 1 <= port <= 16:
        raise ValueError(f"invalid port {port}")
    if not 1 <= level <= MAX_SPEED:
        raise ValueError(f"invalid level {level}")
    payload = bytes((PARAM_ON, 0x01, (level << 4) | level, PARAM_END, port))
    return build_frame(CMD_WRITE, payload, sequence)


# Modes that may be written. Their settings (on speed, schedule times) are
# stored on the controller and are not touched by switching the mode.
WRITABLE_MODES: dict[str, int] = {"off": 1, "on": 2, "schedule": 7}


def build_mode_write(port: int, mode: int, sequence: int) -> bytes:
    """Frame that switches the active mode of `port` (Off, On or Schedule only)."""
    if not 1 <= port <= 16:
        raise ValueError(f"invalid port {port}")
    if mode not in WRITABLE_MODES.values():
        raise ValueError(f"mode {mode} may not be written")
    payload = bytes((PARAM_MODE, 0x01, mode, PARAM_END, port))
    return build_frame(CMD_WRITE, payload, sequence)


def write_result_ok(payload: bytes) -> bool:
    """<block id> <status> pairs up to FF <port>; a status of 1 means failure.

    The trailing FF <port> is not a status (port 1 used to read as a failure).
    """
    for i in range(0, len(payload) - 1, 2):
        if payload[i] == PARAM_END:
            break
        if payload[i + 1] == 1:
            return False
    return True


def port_level_now(data: bytes) -> int | None:
    """Level a port outputs right now, from block 0x03; None if malformed."""
    # bit 7 is set for a moment while the level changes (8a right after setting 10)
    if len(data) < 3 or data[2] & 0x0F > MAX_SPEED:
        return None
    return data[2] & 0x0F


def parse_ports(data: bytes) -> dict[int, dict[str, int]]:
    """Block 0x07: {port: {"type": code, "level": level now}}, malformed entries skipped."""
    ports: dict[int, dict[str, int]] = {}
    for i in range(0, len(data) - 6, 7):
        port, type_code, level = data[i], int.from_bytes(data[i + 1 : i + 3], "big"), data[i + 3] & 0x0F
        if 1 <= port <= 16 and level <= MAX_SPEED:
            ports[port] = {"type": type_code, "level": level}
    return ports


def find_block(blocks: list[dict], param_id: int) -> bytes | None:
    for block in blocks:
        if block["id"] == param_id and not block.get("truncated"):
            return bytes.fromhex(block["data"])
    return None


# --- Schedule times (block 0x17) ---------------------------------------------
# Read and written as 17 04 <on hh> <on mm> <off hh> <off mm> (the app's
# s12.setModelData, work type 7). FF FF means "no on" or "no off" time.
# Verified by reading the LED port of a CTR89Q: 0d 00 01 00 = 13:00-01:00.

SCHEDULE_UNSET = 0xFFFF


def parse_schedule(data: bytes) -> tuple[int | None, int | None] | None:
    """(on, off) in minutes after midnight, None for an unset time; None if malformed."""
    if len(data) != 4:
        return None
    result: list[int | None] = []
    for hh, mm in (data[0:2], data[2:4]):
        if hh == 0xFF and mm == 0xFF:
            result.append(None)
        elif hh < 24 and mm < 60:
            result.append(hh * 60 + mm)
        else:
            return None
    return result[0], result[1]


def schedule_bytes(on: int, off: int) -> bytes:
    for value in (on, off):
        if not 0 <= value < 1440:
            raise ValueError(f"invalid time {value}")
    if on == off:
        raise ValueError("on and off time must differ")
    return bytes((on // 60, on % 60, off // 60, off % 60))


def build_schedule_write(port: int, on: int, off: int, sequence: int) -> bytes:
    """Frame that sets the schedule times of `port` (minutes after midnight)."""
    if not 1 <= port <= 16:
        raise ValueError(f"invalid port {port}")
    payload = bytes((PARAM_SCHEDULE, 0x04)) + schedule_bytes(on, off) + bytes((PARAM_END, port))
    return build_frame(CMD_WRITE, payload, sequence)
