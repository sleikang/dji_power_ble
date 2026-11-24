"""Offline tests for the DJI Power DUML codec and payload decoders.

The golden frames are real DJI frames captured from a station, so the parser
and the builder are validated byte-exact instead of merely round-tripping.
"""

from __future__ import annotations

import struct
import sys

import pytest

from dji_power_ble.duml import (  # noqa: E402
    DumlPacket,
    DumlStream,
    ProtocolError,
    crc8,
    crc16,
    decrypt_legacy,
    encrypt_legacy,
)
from dji_power_ble.protocol import (  # noqa: E402
    build_charge_limits_value,
    build_eco_value,
    build_get_payload,
    build_port_switch_value,
    build_reserve_value,
    build_set_payload,
    build_time_periods_value,
    build_tlv,
    normalize_time_periods,
    parse_charge_limits,
    parse_eco_mode,
    parse_keyed_snapshot,
    parse_keyed_values,
    parse_lamp,
    parse_power_switches,
    parse_report,
    parse_set_ack,
    parse_station_rules,
    parse_time_periods,
)

# Frames 1-2 are complete on-the-wire captures; frames 3-4 are documented
# without their trailing CRC-16, so the test completes them locally.
GOLDEN = (
    # (frame_hex, source, destination, sequence, attributes, cmd_set, cmd_id, payload_hex)
    ("550e0466030a9da58003df00a792", 0x03, 0x0A, 0xA59D, 0x80, 0x03, 0xDF, "00"),
    (
        "551904e4030a9ea58003e0000000002f87ca7a8601000055e7",
        0x03, 0x0A, 0xA59E, 0x80, 0x03, 0xE0, "000000002f87ca7a86010000",
    ),
    (
        "552204ea020780924007450f3030313734393331393238363130320435313630",
        0x02, 0x07, 0x9280, 0x40, 0x07, 0x45, "0f3030313734393331393238363130320435313630",
    ),
    ("551104920208ffab40028e00011c00", 0x02, 0x08, 0xABFF, 0x40, 0x02, 0x8E, "00011c00"),
)


def test_crc_initials() -> None:
    assert crc8(b"\x55\x0e\x04") == 0x66
    assert crc16(bytes.fromhex("550e0466030a9da58003df00")) == 0x92A7


@pytest.mark.parametrize("frame_hex,source,dest,seq,attributes,cmd_set,cmd_id,payload", GOLDEN)
def test_golden_frames_parse_and_rebuild(
    frame_hex, source, dest, seq, attributes, cmd_set, cmd_id, payload
) -> None:
    raw = bytes.fromhex(frame_hex)
    if len(raw) != (raw[1] | ((raw[2] & 0x03) << 8)):
        raw += crc16(raw).to_bytes(2, "little")  # documented capture without CRC
    packet = DumlPacket.decode(raw)
    assert (packet.source, packet.destination, packet.sequence) == (source, dest, seq)
    assert (packet.attributes, packet.command_set, packet.command_id) == (
        attributes,
        cmd_set,
        cmd_id,
    )
    assert packet.payload.hex() == payload
    assert packet.version == 1
    assert packet.encode() == raw


def test_stream_reassembles_fragments_with_noise() -> None:
    stream = DumlStream()
    first = DumlPacket(0x02, 0xAB, 0x0102, 0x20, 0x5A, 0x60, b"hello-dji").encode()
    second = DumlPacket(0x02, 0xAB, 0x0103, 0x20, 0x5A, 0x63, b"x").encode()
    data = b"\x00\x55\x00noise" + first + second
    packets = []
    for index in range(0, len(data), 3):
        packets += stream.feed(data[index : index + 3])
    assert [packet.command_id for packet in packets] == [0x60, 0x63]
    assert packets[0].payload == b"hello-dji"


def test_bad_crc_rejected() -> None:
    raw = bytearray(bytes.fromhex(GOLDEN[0][0]))
    raw[3] ^= 0xFF
    with pytest.raises(ProtocolError):
        DumlPacket.decode(bytes(raw))


def test_legacy_transport_roundtrip() -> None:
    payload = b"power-station-payload"
    assert decrypt_legacy(encrypt_legacy(payload)) == payload


def test_get_payload_layout() -> None:
    assert build_get_payload((0x00, 0x05)) == bytes.fromhex("0000100510")


def test_keyed_values_roundtrip() -> None:
    value = build_set_payload([(0x0D, b"\x01\x02\x03")])
    parsed = parse_keyed_values(b"\x00\x00\x00\x00" + value)
    assert parsed[0x0D] == b"\x01\x02\x03"
    assert 0x0E in parsed  # the client rules record is always appended


def test_set_ack_status() -> None:
    header = b"\x00" * 2 + b"\x10\x00" + b"\x00" * 12
    good = b"\x00\x00\x00\x00" + header + b"\x05\x10\x04\x00" + b"\x00\x00\x00\x00"
    parse_set_ack(good, [0x05])
    bad = good[:-2] + b"\x07\x00"
    with pytest.raises(ProtocolError):
        parse_set_ack(bad, [0x05])


def test_charge_limits_and_rebuild() -> None:
    raw = struct.pack("<6I", 100, 10, 90, 80, 5, 40)
    limits = parse_charge_limits(raw)
    assert limits["recharge_limit"] == 90
    assert limits["discharge_limit"] == 40
    rebuilt = build_charge_limits_value(limits, recharge=95)
    parsed = parse_charge_limits(rebuilt)
    assert parsed["recharge_limit"] == 95 and parsed["discharge_limit"] == 40
    with pytest.raises(ProtocolError):
        build_charge_limits_value(limits, discharge=99)


def test_power_switch_edit_preserves_rows() -> None:
    value = build_tlv(0x100D, b"\x02\x01\x01\x00\x00") + build_tlv(0x100D, b"\x04\x01\x02\xff")
    rows = parse_power_switches(value)
    edited = build_port_switch_value(rows, (2, 1), False)
    rows_out = parse_power_switches(edited)
    assert rows_out[0]["switch"] == 2
    assert rows_out[1]["row"][3:] == b"\xff"  # unrelated tail bytes are kept


def test_station_rules() -> None:
    mask = sum(1 << bit for bit in (0, 5, 6, 11, 17))
    binary = struct.pack("<HI", 21, mask)
    text = binary.hex().encode()
    value = len(text).to_bytes(2, "little") + text
    assert sorted(parse_station_rules(value)) == [0, 5, 6, 11, 17]


def test_eco_mode_decoding_and_edit() -> None:
    eco = bytearray(86)
    eco[0], eco[1], eco[2], eco[3], eco[16], eco[17] = 1, 3, 1, 2, 3, 2
    eco[4:16] = struct.pack("<3I", 900, 100, 500)
    eco[18:30] = struct.pack("<3I", 1500, 100, 800)
    eco[30:42] = struct.pack("<3I", 1500, 100, 1200)
    data = parse_eco_mode(bytes(eco))
    assert data["energy_saver_mode"] == "time_of_use"
    assert data["off_peak_charge_power"] == 500
    assert data["recharge_power"] == 800
    assert data["discharge_power"] == 1200
    edited = build_eco_value(bytes(eco), mode="scheduled", off_peak_charge=False)
    parsed = parse_eco_mode(edited)
    assert parsed["energy_saver_mode"] == "scheduled"
    assert parsed["off_peak_charge_enabled"] is False
    assert parsed["off_peak_charge_power"] == 500


def test_reserve_edit() -> None:
    current = b"\x01\x02\x05\x00\x00\x00"
    edited = build_reserve_value(current, enabled=True, percent=20)
    assert edited[1] == 1 and int.from_bytes(edited[2:4], "little") == 20
    assert edited[4:] == current[4:]


def test_lamp_record() -> None:
    lamp = parse_lamp(b"\x02\x64\x0a\x64")
    assert lamp["lamp_state"] == "on" and lamp["lamp_brightness"] == 100


def test_time_periods_roundtrip() -> None:
    periods = [
        {"type": "peak", "days": ["mon", "tue"], "start": "18:00", "end": "22:00"},
        {"type": "off_peak", "days": ["mon", "tue"], "start": "22:00", "end": "08:00"},
    ]
    value = build_time_periods_value(periods)
    assert parse_time_periods(value) == normalize_time_periods(periods)
    with pytest.raises(ProtocolError):
        normalize_time_periods(
            [
                {"type": "peak", "days": ["mon"], "start": "18:00", "end": "20:00"},
                {"type": "peak", "days": ["mon"], "start": "19:00", "end": "21:00"},
            ]
        )


def test_keyed_snapshot_from_synthetic_get_reply() -> None:
    header = b"\x00\x00\x10\x00" + struct.pack("<Q", 0) + b"\x00" * 4
    body = (
        bytes((0x05, 0x10))
        + (24).to_bytes(2, "little")
        + struct.pack("<6I", 100, 10, 90, 80, 5, 40)
        + bytes((0x0C, 0x10))
        + (13).to_bytes(2, "little")
        + struct.pack("<3I", 0, 1800, 0)
        + b"\x00"
    )
    state = parse_keyed_snapshot(b"\x00\x00\x00\x00" + header + body)
    assert state["recharge_limit"] == 90
    assert state["screen_timeout"] == 1800
    assert state["temperature_unit"] == "celsius"


def test_report_decoding() -> None:
    battery = bytearray(20)
    battery[0:2] = (7800).to_bytes(2, "little")    # centi-percent -> 78 %
    battery[2:4] = (100).to_bytes(2, "little")     # 100 min remaining
    battery[4] = 2                                 # discharging
    battery[5:7] = (7800).to_bytes(2, "little")
    battery[9:11] = (2500).to_bytes(2, "little", signed=True)  # 25.00 C
    battery[11] = 2
    battery[12] = 2

    port = bytearray(12)
    port[0] = 1
    port[1] = 2  # AC
    port[2] = 1
    port[3:5] = (100).to_bytes(2, "little")
    group = bytes((2,)) + build_tlv(0x3033, build_tlv(0x3034, bytes(port)))
    power = bytes((100, 0, 0, 0)) + build_tlv(0x3031, build_tlv(0x3032, group))
    payload = build_tlv(0x3030, power) + build_tlv(0x3020, bytes(battery))

    state = parse_report(payload)
    assert state["battery_percent"] == 78.0
    assert state["duration_min"] == 100
    assert state["temperature"] == 25.0
    assert state["output_total_w"] == 100
    assert state["ac_output_w"] == 100
    assert state["interfaces"][0]["type"] == "ac"
    assert state["primary_battery_status"] == "discharging"


# --- cloud helpers ---------------------------------------------------------
def test_signed_headers_shape(monkeypatch) -> None:
    from dji_power_ble import cloud

    monkeypatch.setattr(cloud.time, "time", lambda: 1700000000.0)
    monkeypatch.setattr(cloud.uuid, "uuid4", lambda: type("U", (), {"hex": "abcdef123456"})())
    headers = cloud.signed_headers(cloud.CLIENT_NAME, "dji-home-test")
    assert headers["AppId-Mc"] == "cr-app"
    assert headers["Timestamp-Mc"] == "1700000000"
    assert headers["InvokeId-Mc"] == "DeviceId-Mc1700000000abcdef"
    material = (
        "AppId-Mc" "cr-app"
        "ClientName-Mc" + cloud.CLIENT_NAME +
        "DeviceId-Mc" "dji-home-test"
        "InvokeId-Mc" "DeviceId-Mc1700000000abcdef"
        "Timestamp-Mc" "1700000000"
    )
    import base64, hashlib, hmac
    expected = base64.b64encode(
        hmac.new(cloud.SIGN_MC_KEY.encode(), material.encode(), hashlib.sha1).digest()
    ).decode()
    assert headers["Sign-Mc"] == expected


def test_extract_devices() -> None:
    from dji_power_ble.cloud import extract_devices

    payload = {
        "data": {
            "dy_devices": [
                {
                    "base_info": {"name": "庭院电源", "sn": "7X3ZK1A0000001"},
                    "pair_info": {"pair_key": "0123456789abcdef0123456789abcdef", "pair_uuid": "u1"},
                },
                {"base_info": {"name": "no key"}, "pair_info": {}},
            ],
            "cr_devices": [
                {
                    "base_info": {"name": "Power 2000", "sn": "9ABCD00000002"},
                    "pair_info": {"pair_key": "fedcba9876543210fedcba9876543210"},
                }
            ],
        }
    }
    devices = extract_devices(payload)
    assert [device.sn for device in devices] == ["7X3ZK1A0000001", "9ABCD00000002"]
    assert devices[0].pair_key == "0123456789abcdef0123456789abcdef"
