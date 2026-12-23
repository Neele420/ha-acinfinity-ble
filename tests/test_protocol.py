"""Tests for protocol.py. Run: python -I tests/test_protocol.py (from the repo root)."""

import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "protocol", ROOT / "custom_components" / "acinfinity_ble" / "protocol.py"
)
p = importlib.util.module_from_spec(spec)
sys.modules["protocol"] = p
spec.loader.exec_module(p)

# Advertisement captured from a CTR89Q, MAC replaced by zeros.
ADV = bytes.fromhex("0000000000004c4e48554c0d14c007b21a68000100002f08000000")


def test_crc() -> None:
    assert p.crc16(b"123456789") == bytes.fromhex("29b1")


def test_read_request_matches_app_layout() -> None:
    frame = p.build_read_request(1, p.DEFAULT_READ_IDS, 3)
    assert frame.hex(" ").upper() == "A5 00 00 05 00 03 77 AA 00 01 10 20 04 FF 01 48 64"


def test_frame_roundtrip() -> None:
    frame = p.build_read_request(2, [0x10], 0x1234)
    parsed = p.parse_frame(frame)
    assert parsed.sequence == 0x1234 and parsed.command == p.CMD_READ
    assert parsed.header_crc_ok and parsed.body_crc_ok
    assert parsed.payload == bytes((0x10, 0xFF, 0x02))
    assert p.expected_frame_length(frame[:8]) == len(frame)


def test_tlv() -> None:
    blocks = p.parse_tlv(bytes.fromhex("10 00 01 02 12 00 01 45 ff 01".replace(" ", "")), length_bytes=2)
    assert blocks[0]["mode"] == "on"
    assert blocks[1]["on_byte_high_nibble"] == 4 and blocks[1]["on_byte_low_nibble"] == 5


def test_advertisement() -> None:
    adv = p.parse_advertisement(ADV)
    assert adv is not None
    assert adv.device_type == 20 and p.device_type_name(adv.device_type).startswith("Controller AI+")
    assert adv.protocol_version == 13 and adv.port_count == 8
    assert adv.temperature == 19.70 and adv.humidity == 67.60
    assert p.parse_advertisement(ADV[:-1]) is None


def test_rejects_bad_input() -> None:
    for bad in ((300, [0x10]), (1, []), (1, [0xFF])):
        try:
            p.build_read_request(bad[0], bad[1], 1)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")

# Real answer of a CTR89Q to the port 1 read request above (seq 0x6140).
RESPONSE = bytes.fromhex("a51d000f6140d5f700011001072001010405010000000" "0ff013669")
STATUS = bytes.fromhex(
    "1eff02090d8d018805000091040000000000000000000000000000ffff000001f000000190ffff00120700a67113ecffff00"
    "1202f00000ffffffff000001f00000ffffffff000001f00000ffffffff000001f00000ffffffff000001f00000ffffffff00"
    "0001f00000ffffffff000001f0000001e208c0026218060362004905e707b2066717ca076700590b2102fa0c4101f5"
)


def test_real_response() -> None:
    frame = p.parse_frame(RESPONSE)
    assert frame.header_crc_ok and frame.body_crc_ok
    assert frame.sequence == 0x6140 and frame.flags == 0x1D and frame.command == 1
    blocks = p.parse_tlv(frame.payload)
    assert [b["id"] for b in blocks] == [0x10, 0x20, 0x04]
    assert blocks[0]["mode"] == "schedule"


def test_status() -> None:
    assert len(STATUS) == 147
    values = p.parse_status(STATUS, 8)
    assert values == {
        "probe_temperature": 22.40, "probe_humidity": 61.50, "probe_vpd": 0.73,
        "controller_temperature": 19.70, "controller_humidity": 60.90, "controller_vpd": 0.89,
        "sensor_11": 762, "sensor_12": 50.1,
    }, values
    assert p.parse_status(STATUS, 4) is None  # wrong port count must not yield garbage
    assert p.parse_status(RESPONSE) is None


def test_on_speed_write() -> None:
    frame = p.build_on_speed_write(2, 0x41, 5, 7)
    parsed = p.parse_frame(frame)
    assert parsed.command == p.CMD_WRITE and parsed.header_crc_ok and parsed.body_crc_ok
    assert parsed.payload.hex(" ") == "12 01 51 ff 02"
    assert p.on_byte_speed(0x41) == 4 and p.on_byte_speed(0x51) == 5
    assert p.build_on_speed_write(1, 0x5A, 10, 1)[10:15].hex(" ") == "12 01 aa ff 01"
    for bad in ((0, 0x41, 5), (2, 0x41, 11), (2, 0x41, -1), (17, 0x41, 1)):
        try:
            p.build_on_speed_write(bad[0], bad[1], bad[2], 1)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")


def test_write_result() -> None:
    assert p.write_result_ok(bytes.fromhex("1200ff02"))
    assert not p.write_result_ok(bytes.fromhex("1201ff02"))


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print("ok", t.__name__)
    print(f"{len(tests)} tests passed")


def test_mode_write_frame():
    pr = p
    frame = pr.build_mode_write(1, pr.WRITABLE_MODES["schedule"], 7)
    parsed = pr.parse_frame(frame)
    assert parsed.command == pr.CMD_WRITE
    assert parsed.payload == bytes((0x10, 0x01, 0x07, 0xFF, 0x01))
    assert parsed.header_crc_ok and parsed.body_crc_ok


def test_mode_write_refuses_other_modes():
    import pytest

    pr = p
    for mode in (0, 3, 4, 5, 6, 8, 18):
        with pytest.raises(ValueError):
            pr.build_mode_write(1, mode, 1)
    with pytest.raises(ValueError):
        pr.build_mode_write(0, 7, 1)


def test_schedule_block():
    assert p.parse_schedule(bytes.fromhex("0d000100")) == (780, 60)
    assert p.parse_schedule(bytes.fromhex("ffff0100")) == (None, 60)
    assert p.parse_schedule(bytes.fromhex("1900")) is None
    assert p.parse_schedule(bytes.fromhex("19000100")) is None  # hour 25
    frame = p.build_schedule_write(1, 780, 60, 0x1234)
    parsed = p.parse_frame(frame)
    assert parsed.command == p.CMD_WRITE and parsed.header_crc_ok and parsed.body_crc_ok
    assert parsed.payload == bytes.fromhex("17040d000100ff01")
    import pytest
    with pytest.raises(ValueError):
        p.build_schedule_write(1, 780, 780, 1)
    with pytest.raises(ValueError):
        p.build_schedule_write(1, 1440, 60, 1)
    with pytest.raises(ValueError):
        p.build_schedule_write(0, 780, 60, 1)


def test_led_level_write_sets_both_levels():
    # LED port: on byte 0x59 = On level 5, schedule level 9 (set in the vendor app)
    assert p.on_byte_auto_level(0x59) == 9 and p.on_byte_speed(0x59) == 5
    parsed = p.parse_frame(p.build_led_level_write(1, 10, 7))
    assert parsed.payload == bytes.fromhex("1201aaff01") and parsed.body_crc_ok
    assert p.parse_frame(p.build_led_level_write(1, 7, 8)).payload == bytes.fromhex("120177ff01")
    import pytest
    for bad in (0, 11):
        with pytest.raises(ValueError):
            p.build_led_level_write(1, bad, 7)


def test_write_result_port_1_is_not_a_failure():
    assert p.write_result_ok(bytes.fromhex("1700ff01"))
    assert p.write_result_ok(bytes.fromhex("1200ff01"))
    assert not p.write_result_ok(bytes.fromhex("1701ff01"))


def test_port_level_now():
    assert p.port_level_now(bytes.fromhex("019009000000")) == 9
    assert p.port_level_now(bytes.fromhex("13ec06000000")) == 6
    assert p.port_level_now(bytes.fromhex("ffff00000000")) == 0
    assert p.port_level_now(bytes.fromhex("0190")) is None
    assert p.port_level_now(bytes.fromhex("0190ff000000")) is None


def test_parse_ports():
    data = bytes.fromhex(
        "01019009000000" "0213ec06000000" "03ffff00000000" "04ffff00000000"
        "05ffff00000000" "06ffff00000000" "07ffff00000000" "08ffff00000000"
    )
    ports = p.parse_ports(data)
    assert ports[1] == {"type": 0x0190, "level": 9} and ports[2] == {"type": 0x13EC, "level": 6}
    assert ports[3]["type"] == p.PORT_EMPTY and len(ports) == 8
    assert p.PORT_DEVICE_KINDS[ports[1]["type"]] == "led" and p.PORT_DEVICE_KINDS[ports[2]["type"]] == "fan"
    assert p.parse_ports(bytes.fromhex("0101900f000000")) == {}  # level 15 invalid


def test_level_change_flag_is_ignored():
    assert p.port_level_now(bytes.fromhex("01908a000000")) == 10
    assert p.parse_ports(bytes.fromhex("0101908a000000"))[1]["level"] == 10
