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
    blocks = p.parse_tlv(bytes.fromhex("10 00 01 02 12 00 01 45 ff 01".replace(" ", "")))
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


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print("ok", t.__name__)
    print(f"{len(tests)} tests passed")
