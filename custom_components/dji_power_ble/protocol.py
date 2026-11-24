"""DJI Power keyed-configuration and telemetry protocol layer.

This module is framework agnostic: it only converts bytes to data and data to
bytes. The BLE transport lives in ``client.py``.

Payload shapes (all little endian):

* keyed header (16 bytes): ``slot(u16) 0x0010 timestamp(u64 ms) pad(4)``
* key:value record:        ``key(u8) 0x10 length(u16) value[length]``
* telemetry tree:          ``tag(u16) length(u16) value[length]``
* GET request:             ``0x00`` + ``(key, 0x10)`` per requested key
* GET/SET response:        ``status(u32)`` + 16-byte header + records
"""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Iterable

from .const import (
    ACCESSORY_INPUT_FORMS,
    ACCESSORY_TYPES,
    CAR_CHARGER_FIELDS,
    CAR_CHARGER_MODES,
    CLIENT_RULES_VALUE,
    ENERGY_SAVER_MODES,
    GRID_TIED_MODES,
    GROUP_TYPES,
    INTERFACE_TYPES,
    KEY_ACCESSORIES,
    KEY_BASE_INFO,
    KEY_CAR_CHARGERS,
    KEY_CHARGE_LIMITS,
    KEY_DISPLAY,
    KEY_ECO_MODE,
    KEY_ENERGY_STORAGE,
    KEY_EXPANSION,
    KEY_LAMP,
    KEY_NETWORK,
    KEY_POWER_SWITCH,
    KEY_RULES,
    KEY_TIMEZONE,
    KEY_TIME_PERIODS,
    METER_PHASES,
    RULE_AUTO_CAR_THRESHOLD,
    RULE_AUTO_RESUME,
    RULE_ENERGY_SAVER,
    RULE_GRID_TIED,
    RULE_PORT_SWITCH,
    TIME_PERIOD_DAYS,
)
from .duml import ProtocolError

HEADER_MARKER = b"\x10\x00"
KEYED_HEADER_LEN = 16
ENVELOPE_LEN = 4  # status u32 prepended to GET/SET replies


# --- generic TLV helpers ----------------------------------------------------
@dataclasses.dataclass(frozen=True, slots=True)
class Tlv:
    """One 16-bit-tag record."""

    tag: int
    value: bytes


def parse_tlvs(data: bytes, *, strict: bool = False) -> list[Tlv]:
    """Parse ``tag(u16) length(u16) value`` records."""
    records: list[Tlv] = []
    offset = 0
    while offset + 4 <= len(data):
        tag = int.from_bytes(data[offset : offset + 2], "little")
        length = int.from_bytes(data[offset + 2 : offset + 4], "little")
        end = offset + 4 + length
        if end > len(data):
            if strict:
                raise ProtocolError("truncated TLV record")
            break
        records.append(Tlv(tag, data[offset + 4 : end]))
        offset = end
    if strict and offset != len(data):
        raise ProtocolError("trailing bytes after TLV records")
    return records


def collect(records: Iterable[Tlv], tag: int) -> list[bytes]:
    """Return the values of every record with the given tag."""
    return [record.value for record in records if record.tag == tag]


def build_tlv(tag: int, value: bytes) -> bytes:
    """Encode one TLV record."""
    return tag.to_bytes(2, "little") + len(value).to_bytes(2, "little") + value


def ascii_field(value: bytes) -> str | None:
    """Decode a NUL padded ASCII field, or None when unusable."""
    try:
        text = value.split(b"\x00", 1)[0].decode("ascii")
    except UnicodeDecodeError:
        return None
    return text if text.strip() and text.isprintable() else None


# --- keyed configuration ----------------------------------------------------
def build_keyed_header(timestamp_ms: int | None = None) -> bytes:
    """Build the shared 16-byte keyed configuration header."""
    if timestamp_ms is None:
        timestamp_ms = int(time.time() * 1000)
    if not 0 <= timestamp_ms <= 0xFFFFFFFFFFFFFFFF:
        raise ProtocolError("timestamp must fit in 64 bits")
    return b"\x00\x00" + HEADER_MARKER + timestamp_ms.to_bytes(8, "little") + b"\x00" * 4


def build_get_payload(keys: Iterable[int]) -> bytes:
    """Build a ``0x60`` GET request: operation 0x00 plus (key, 0x10) pairs."""
    payload = b"\x00"
    for key in keys:
        if not 0 <= key <= 0xFF:
            raise ProtocolError("key id must fit in 8 bits")
        payload += bytes((key, 0x10))
    return payload


def build_set_payload(
    entries: Iterable[tuple[int, bytes]],
    *,
    timestamp_ms: int | None = None,
    include_rules: bool = True,
) -> bytes:
    """Build a ``0x63`` SET body (header + records, plus the client rules record)."""
    payload = build_keyed_header(timestamp_ms)
    for key, value in entries:
        if not 0 <= key <= 0xFF:
            raise ProtocolError("key id must fit in 8 bits")
        if len(value) > 0xFFFF:
            raise ProtocolError("keyed value is too long")
        payload += bytes((key, 0x10)) + len(value).to_bytes(2, "little") + value
    if include_rules:
        payload += bytes((KEY_RULES, 0x10)) + len(CLIENT_RULES_VALUE).to_bytes(2, "little")
        payload += CLIENT_RULES_VALUE
    return payload


def _keyed_body(payload: bytes) -> bytes:
    """Strip the envelope (status u32) and the 16-byte keyed header."""
    if len(payload) >= ENVELOPE_LEN + KEYED_HEADER_LEN and payload[6:8] == HEADER_MARKER:
        return payload[ENVELOPE_LEN + KEYED_HEADER_LEN :]
    if len(payload) >= KEYED_HEADER_LEN and payload[2:4] == HEADER_MARKER:
        return payload[KEYED_HEADER_LEN:]
    return payload


def parse_keyed_values(payload: bytes) -> dict[int, bytes]:
    """Parse ``key(u8) 0x10 length(u16) value`` records."""
    values: dict[int, bytes] = {}
    body = _keyed_body(payload)
    offset = 0
    while offset + 4 <= len(body):
        key = body[offset]
        marker = body[offset + 1]
        length = int.from_bytes(body[offset + 2 : offset + 4], "little")
        end = offset + 4 + length
        if marker != 0x10 or end > len(body):
            raise ProtocolError("malformed keyed-config record")
        values[key] = body[offset + 4 : end]
        offset = end
    if offset != len(body):
        raise ProtocolError("trailing bytes in keyed-config payload")
    return values


def parse_set_ack(payload: bytes, expected_keys: Iterable[int]) -> None:
    """Verify that every requested key returned status zero."""
    statuses = parse_keyed_values(payload)
    for key in expected_keys:
        value = statuses.get(key)
        if value is None:
            raise ProtocolError(f"SET reply omitted key 0x{key:02X}")
        if len(value) != 4:
            raise ProtocolError(f"SET status for key 0x{key:02X} is malformed")
        if int.from_bytes(value, "little"):
            raise ProtocolError(
                f"SET key 0x{key:02X} failed with status {int.from_bytes(value, 'little')}"
            )


def parse_status(payload: bytes) -> int:
    """Return the u32 status of a GET/SET reply, or -1 when absent."""
    return int.from_bytes(payload[:4], "little") if len(payload) >= 4 else -1


# --- decoders --------------------------------------------------------------
def parse_charge_limits(value: bytes) -> dict[str, int]:
    """Decode six u32 limits: recharge max/min/current, discharge max/min/current."""
    if len(value) != 24:
        raise ProtocolError("charge-limit record must hold six u32 values")
    values = [int.from_bytes(value[i : i + 4], "little") for i in range(0, 24, 4)]
    result: dict[str, int] = {}
    for name, (maximum, minimum, current) in zip(
        ("recharge_limit", "discharge_limit"), (values[:3], values[3:])
    ):
        if not 0 <= minimum < maximum <= 100 or not minimum <= current <= maximum:
            raise ProtocolError("station reported invalid charge limits")
        result[name] = current
        result[f"{name}_min"] = minimum
        result[f"{name}_max"] = maximum
    if result["discharge_limit"] >= result["recharge_limit"]:
        raise ProtocolError("discharge limit must stay below the recharge limit")
    return result


def parse_power_switches(value: bytes) -> list[dict[str, int]]:
    """Decode port switch rows: ``type(u8) seq(u8) switch(u8) [tail]``."""
    switches: list[dict[str, int]] = []
    seen: set[tuple[int, int]] = set()
    for record in parse_tlvs(value, strict=True):
        row = record.value
        if len(row) < 3:
            raise ProtocolError("power-switch row is too short")
        identity = (row[0], row[1])
        if identity in seen:
            raise ProtocolError("duplicate power-switch row")
        seen.add(identity)
        switches.append({"type": row[0], "seq": row[1], "switch": row[2], "row": row})
    return switches


def parse_station_rules(value: bytes) -> list[int]:
    """Decode the station's rule mask.

    The record is a u16 text length followed by ASCII hex that decodes to a
    u16 rule count and a little-endian bit mask.
    """
    if len(value) < 2 or len(value) != 2 + int.from_bytes(value[:2], "little"):
        raise ProtocolError("rules record length does not match its text")
    text = value[2:].split(b"\x00", 1)[0]
    if len(text) < 4:
        return []
    try:
        decoded = bytes.fromhex(text.decode("ascii"))
    except (UnicodeDecodeError, ValueError) as error:
        raise ProtocolError("rules record is not hexadecimal text") from error
    count = int.from_bytes(decoded[:2], "little")
    mask = int.from_bytes(decoded[2:6], "little") if len(decoded) >= 6 else 0
    return [rule for rule in range(min(count, mask.bit_length())) if mask >> rule & 1]


def parse_expansion_batteries(value: bytes) -> list[dict[str, object]]:
    """Decode the expansion-battery list (repeated 0x100F rows)."""
    rows = collect(parse_tlvs(value, strict=True), 0x100F)
    packs: list[dict[str, object]] = []
    serials: set[str] = set()
    for row in rows:
        if len(row) < 31:
            raise ProtocolError("expansion-battery row is too short")
        capacity = int.from_bytes(row[7:11], "little")
        if not capacity:
            continue  # inactive slot
        serial = ascii_field(row[15:31])
        if serial is None or serial in serials:
            raise ProtocolError("expansion-battery row has no unique serial")
        serials.add(serial)
        percent = int.from_bytes(row[1:3], "little") / 100
        temperature = None
        if len(row) >= 34 and row[33] in (1, 2, 3):
            temperature = int.from_bytes(row[31:33], "little", signed=True) / 100
        firmware = ascii_field(row[34:50]) if len(row) >= 50 else None
        packs.append(
            {
                "seq": row[0],
                "serial_number": serial,
                "battery_percent": percent if percent <= 100 else None,
                "cycle_count": int.from_bytes(row[11:15], "little"),
                "rated_capacity_wh": capacity,
                "temperature": temperature,
                "firmware": firmware,
            }
        )
    return packs


def parse_accessories(value: bytes) -> list[dict[str, object]]:
    """Decode attached accessories (serial numbers are discarded)."""
    accessories: list[dict[str, object]] = []
    for record in parse_tlvs(value, strict=True):
        row = record.value
        if len(row) < 33:
            raise ProtocolError("accessory row must hold at least 33 bytes")
        if row[16]:
            accessories.append(
                {
                    "type": row[16],
                    "type_name": ACCESSORY_TYPES.get(row[16], "unknown"),
                    "firmware": ascii_field(row[17:33]),
                }
            )
    return accessories


def parse_car_chargers(value: bytes) -> list[dict[str, int]]:
    """Decode car-charger rows (65-byte prefix, five 12-byte setting triples)."""
    chargers: list[dict[str, int]] = []
    seen: set[tuple[int, int]] = set()
    for record in parse_tlvs(value, strict=True):
        row = record.value
        if len(row) < 65:
            raise ProtocolError("car-charger row is too short")
        identity = (row[0], row[1])
        if identity in seen:
            raise ProtocolError("duplicate car-charger row")
        seen.add(identity)
        charger: dict[str, int] = {
            "interface_type": row[0],
            "seq": row[1],
            "type": row[2],
            "switch": row[3],
            "mode": row[4],
        }
        for index, field in enumerate(CAR_CHARGER_FIELDS):
            for part_index, part in enumerate(("max", "min", "value")):
                offset = 5 + index * 12 + part_index * 4
                charger[f"{field}_{part}"] = int.from_bytes(row[offset : offset + 4], "little")
        chargers.append(charger)
    return chargers


def energy_saver_mode(eco: bytes) -> str | None:
    """Return the Energy Saver mode the app shows, if recognised."""
    if len(eco) < 86:
        return None
    if eco[1] in (1, 2):
        return ENERGY_SAVER_MODES[eco[1] - 1]
    if eco[1] == 3 and eco[16] in (2, 3):
        return GRID_TIED_MODES[eco[16] - 2]
    return None


def eco_tail_offset(eco: bytes) -> int | None:
    """Return where meter phase and auto-resume start, for known record lengths."""
    if len(eco) == 86:
        return 79
    return 96 if len(eco) >= 103 else None


def _manual_power(value: bytes, base: int) -> tuple[int, int, int]:
    maximum = int.from_bytes(value[base : base + 4], "little")
    minimum = int.from_bytes(value[base + 4 : base + 8], "little")
    actual = int.from_bytes(value[base + 8 : base + 12], "little")
    if minimum > maximum or not minimum <= actual <= maximum:
        raise ProtocolError("manual power bounds are inconsistent")
    return minimum, maximum, actual


def parse_eco_mode(eco: bytes) -> dict[str, object]:
    """Decode DJI Home's Energy Saver record (key 0x18)."""
    data: dict[str, object] = {
        "eco_available": eco[0] == 1 if len(eco) >= 1 else None,
        "energy_saver_mode": energy_saver_mode(eco),
        "eco_grid_mode": eco[16] if len(eco) >= 17 else None,
        "eco_meter_linked": bool(eco[42:79].replace(b"\x00", b"")) if len(eco) >= 79 else None,
        "peak_discharge_enabled": eco[2] == 1 if len(eco) >= 3 else None,
        "off_peak_charge_enabled": eco[3] == 1 if len(eco) >= 4 else None,
        "power_adjustment": {1: "automatic", 2: "manual"}.get(eco[17]) if len(eco) >= 18 else None,
        "meter_phase": None,
        "auto_resume_enabled": None,
        "off_peak_charge_power": None,
        "off_peak_charge_power_bounds": None,
        "recharge_power": None,
        "recharge_power_bounds": None,
        "discharge_power": None,
        "discharge_power_bounds": None,
    }
    if len(eco) >= 86:
        try:
            data["off_peak_charge_power_bounds"] = _manual_power(eco, 4)[:2]
            data["off_peak_charge_power"] = _manual_power(eco, 4)[2]
        except ProtocolError:
            pass
    if (offset := eco_tail_offset(eco)) is not None:
        data["meter_phase"] = METER_PHASES.get(int.from_bytes(eco[offset : offset + 2], "little"))
        data["auto_resume_enabled"] = eco[offset + 6] == 1
    if len(eco) >= 86 and eco[1] == 3 and eco[16] == 3 and eco[17] == 2:
        for name, base in (("recharge_power", 18), ("discharge_power", 30)):
            try:
                minimum, maximum, actual = _manual_power(eco, base)
            except ProtocolError:
                continue
            data[name] = actual
            data[f"{name}_bounds"] = (minimum, maximum)
    return data


def parse_lamp(value: bytes) -> dict[str, object]:
    """Decode the lamp record (key 0x1B): state, brightness, floor, ceiling."""
    if len(value) < 2:
        raise ProtocolError("lamp record is too short")
    result: dict[str, object] = {
        "lamp_state": {1: "off", 2: "on", 3: "sos"}.get(value[0]),
        "lamp_brightness": value[1],
    }
    if len(value) >= 4:
        result["lamp_brightness_min"] = value[2]
        result["lamp_brightness_max"] = value[3]
    return result


def parse_display(value: bytes) -> dict[str, object]:
    """Decode key 0x0C: device/screen/AC timeouts (s) and the temperature unit."""
    result: dict[str, object] = {}
    if len(value) >= 12:
        result["device_timeout"] = int.from_bytes(value[0:4], "little")
        result["screen_timeout"] = int.from_bytes(value[4:8], "little")
        result["ac_timeout"] = int.from_bytes(value[8:12], "little")
    if len(value) >= 13:
        result["temperature_unit"] = {0: "celsius", 1: "fahrenheit"}.get(value[12], "unknown")
    return result


def parse_base_info(value: bytes) -> dict[str, object]:
    """Decode key 0x00: firmware, dongle firmware, cycles, maintenance charging."""
    result: dict[str, object] = {}
    if len(value) >= 23:
        if firmware := ascii_field(value[7:23]):
            result["firmware"] = firmware
    if len(value) >= 40:
        if dongle := ascii_field(value[24:40]):
            result["dongle_firmware"] = dongle
    if len(value) >= 44:
        result["capacity_wh"] = int.from_bytes(value[40:44], "little")
    if len(value) >= 46:
        result["battery_cycle_count"] = int.from_bytes(value[44:46], "little")
    if len(value) >= 53:
        result["maintenance_charging"] = {1: False, 2: True}.get(value[52])
    return result


def parse_keyed_snapshot(payload: bytes) -> dict[str, object]:
    """Decode a GET reply / settings push into flat station state."""
    keyed = parse_keyed_values(payload)
    data: dict[str, object] = {f"raw_key_{key:02x}": value.hex() for key, value in keyed.items()}

    if (base := keyed.get(KEY_BASE_INFO)) is not None:
        data.update(parse_base_info(base))

    if network := keyed.get(KEY_NETWORK):
        data["cloud_connected"] = bool(network[0]) if network else None

    if KEY_CHARGE_LIMITS in keyed:
        data["charge_limits_valid"] = False
        try:
            data.update(parse_charge_limits(keyed[KEY_CHARGE_LIMITS]))
            data["charge_limits_valid"] = True
        except ProtocolError:
            pass

    if KEY_ENERGY_STORAGE in keyed:
        storage = keyed[KEY_ENERGY_STORAGE]
        data["reserve_available"] = {0: False, 1: True}.get(storage[0]) if storage else None
        data["reserve_enabled"] = {1: True, 2: False}.get(storage[1]) if len(storage) >= 2 else None
        data["reserve_percent"] = int.from_bytes(storage[2:4], "little") if len(storage) >= 4 else None

    if KEY_DISPLAY in keyed:
        data.update(parse_display(keyed[KEY_DISPLAY]))

    if KEY_POWER_SWITCH in keyed:
        data["power_switch_rows"] = None
        data["ac_enabled"] = None
        try:
            rows = parse_power_switches(keyed[KEY_POWER_SWITCH])
        except ProtocolError:
            rows = []
        data["power_switch_rows"] = [
            {
                "type": row["type"],
                "seq": row["seq"],
                "switch": row["switch"],
                "name": {2: "ac", 3: "usb_a", 4: "usb_c", 5: "sdc", 6: "sdc_lite", 7: "cigarette", 8: "xt60"}.get(row["type"], "unknown"),
                "enabled": row["switch"] == 1 if row["switch"] in (1, 2) else None,
                "row": row["row"],
            }
            for row in rows
        ]
        for row in rows:
            if row["type"] == 2 and row["seq"] == 1 and row["switch"] in (1, 2):
                data["ac_enabled"] = row["switch"] == 1

    if KEY_RULES in keyed:
        data["station_rules"] = None
        data["car_auto_threshold"] = None
        data["port_switches_offered"] = None
        try:
            rules = parse_station_rules(keyed[KEY_RULES])
        except ProtocolError:
            rules = []
        data["station_rules"] = rules
        data["car_auto_threshold"] = RULE_AUTO_CAR_THRESHOLD in rules
        data["port_switches_offered"] = RULE_PORT_SWITCH in rules

    if len(timezone := keyed.get(KEY_TIMEZONE, b"")) == 2:
        data["timezone_offset"] = int.from_bytes(timezone, "little", signed=True)

    if KEY_ECO_MODE in keyed:
        data.update(parse_eco_mode(keyed[KEY_ECO_MODE]))

    if KEY_EXPANSION in keyed:
        data["expansion_batteries"] = None
        try:
            data["expansion_batteries"] = parse_expansion_batteries(keyed[KEY_EXPANSION])
        except ProtocolError:
            pass

    if KEY_ACCESSORIES in keyed:
        data["accessories"] = None
        try:
            data["accessories"] = parse_accessories(keyed[KEY_ACCESSORIES])
        except ProtocolError:
            pass

    if KEY_CAR_CHARGERS in keyed:
        data["car_chargers"] = None
        try:
            data["car_chargers"] = parse_car_chargers(keyed[KEY_CAR_CHARGERS])
        except ProtocolError:
            pass

    if KEY_LAMP in keyed:
        data["lamp"] = None
        try:
            data["lamp"] = parse_lamp(keyed[KEY_LAMP])
        except ProtocolError:
            pass

    if KEY_TIME_PERIODS in keyed:
        data["time_periods"] = None
        try:
            data["time_periods"] = parse_time_periods(keyed[KEY_TIME_PERIODS])
        except ProtocolError:
            pass

    return data


# --- telemetry (0x61) ------------------------------------------------------
def _report_tlvs(payload: bytes) -> list[Tlv]:
    body = payload[KEYED_HEADER_LEN:] if len(payload) >= 20 and payload[2:4] == HEADER_MARKER else payload
    return parse_tlvs(body)


def parse_consumer_rows(port: bytes) -> list[str]:
    """Return raw 0x3036 consumer rows (e.g. a drone battery charging)."""
    if len(port) < 8:
        return []
    out: list[str] = []
    for container in collect(parse_tlvs(port[8:]), 0x3035):
        out += [row.hex() for row in collect(parse_tlvs(container), 0x3036)]
    return out


def parse_accessory_inputs(port: bytes) -> tuple[int | None, list[dict[str, object]]]:
    """Decode an SDC accessory head plus its per-input rows."""
    if len(port) < 8:
        return None, []
    for container in collect(parse_tlvs(port[8:]), 0x3038):
        if len(container) < 17:
            continue
        rows_out: list[dict[str, object]] = []
        for rows in collect(parse_tlvs(container[17:]), 0x3039):
            for row in collect(parse_tlvs(rows), 0x303A):
                if len(row) < 13:
                    continue
                rows_out.append(
                    {
                        "form": ACCESSORY_INPUT_FORMS.get(row[0], "unknown"),
                        "output_w": int.from_bytes(row[1:3], "little"),
                        "input_w": int.from_bytes(row[3:5], "little"),
                        "output_v": int.from_bytes(row[5:9], "little") / 100,
                        "input_v": int.from_bytes(row[9:13], "little") / 100,
                    }
                )
        return container[16], rows_out
    return None, []


def parse_report(payload: bytes) -> dict[str, object]:
    """Decode a 0x61 battery + power push."""
    data: dict[str, object] = {}
    top = _report_tlvs(payload)

    if batteries := collect(top, 0x3020):
        battery = batteries[0]
        if len(battery) >= 9:
            data["battery_percent"] = int.from_bytes(battery[0:2], "little") / 100
            data["duration_min"] = int.from_bytes(battery[2:4], "little")
            data["time_type"] = battery[4]
            data["primary_battery_percent"] = int.from_bytes(battery[5:7], "little") / 100
        data["temperature"] = None
        if len(battery) >= 12 and battery[11] in (1, 2, 3):
            data["temperature"] = int.from_bytes(battery[9:11], "little", signed=True) / 100
        data["primary_io_status"] = battery[12] if len(battery) >= 13 else None
        data["primary_battery_status"] = {1: "recharging", 2: "discharging"}.get(data["primary_io_status"])

    if not (powers := collect(top, 0x3030)) or len(powers[0]) < 4:
        return data
    power = powers[0]
    data["output_total_w"] = int.from_bytes(power[0:2], "little")
    data["input_total_w"] = int.from_bytes(power[2:4], "little")

    interfaces: list[dict[str, object]] = []
    group_out: dict[int, int] = {}
    group_in: dict[int, int] = {}
    per_type_out: dict[str, int] = {}
    per_type_in: dict[str, int] = {}

    for container in collect(parse_tlvs(power[4:]), 0x3031):
        for group in collect(parse_tlvs(container), 0x3032):
            if not group:
                continue
            group_type = group[0]
            group_name = GROUP_TYPES.get(group_type, "unknown")
            for wrapper in collect(parse_tlvs(group[1:]), 0x3033):
                for port in collect(parse_tlvs(wrapper), 0x3034):
                    if len(port) < 7:
                        continue
                    type_name = INTERFACE_TYPES.get(port[1], "unknown")
                    out_w = int.from_bytes(port[3:5], "little")
                    in_w = int.from_bytes(port[5:7], "little")
                    item: dict[str, object] = {
                        "group": group_name,
                        "seq": port[0],
                        "type": type_name,
                        "switch_state": port[2],
                        "enabled": port[2] == 1 if port[2] in (1, 2) else None,
                        "output_w": out_w,
                        "input_w": in_w,
                    }
                    accessory_type, accessory_inputs = parse_accessory_inputs(port)
                    if accessory_type is not None:
                        item["accessory_type"] = accessory_type
                        item["accessory_inputs"] = accessory_inputs
                    if consumers := parse_consumer_rows(port):
                        item["consumers"] = consumers
                    interfaces.append(item)
                    group_out[group_type] = group_out.get(group_type, 0) + out_w
                    group_in[group_type] = group_in.get(group_type, 0) + in_w
                    per_type_out[type_name] = per_type_out.get(type_name, 0) + out_w
                    per_type_in[type_name] = per_type_in.get(type_name, 0) + in_w

    data["interfaces"] = interfaces
    data["ac_output_w"] = group_out.get(2, 0)
    data["dc_output_w"] = group_out.get(3, 0)
    data["charge_input_w"] = group_in.get(1, 0)
    data["grid_output_w"] = group_out.get(1, 0)
    for name in ("power", "ac", "usb_a", "usb_c", "sdc", "sdc_lite", "cigarette", "xt60"):
        data[f"{name}_output_w"] = per_type_out.get(name, 0)
        data[f"{name}_input_w"] = per_type_in.get(name, 0)
    return data


# --- tariff periods --------------------------------------------------------
def _minutes(value: object) -> int:
    if (
        not isinstance(value, str)
        or len(value) != 5
        or not value.isascii()
        or value[2] != ":"
        or not value[:2].isdigit()
        or not value[3:].isdigit()
    ):
        raise ProtocolError("period times must use HH:MM")
    hour, minute = int(value[:2]), int(value[3:])
    if hour > 23 or minute > 59:
        raise ProtocolError("period times must be between 00:00 and 23:59")
    return hour * 60 + minute


def normalize_time_periods(periods: object, *, allow_overlap: bool = False) -> list[dict[str, object]]:
    """Validate, order and (for writes) de-overlap recurring price periods."""
    if not isinstance(periods, list):
        raise ProtocolError("periods must be a list")
    canonical: list[tuple[tuple[int, int, int, int], dict[str, object]]] = []
    counts = {"peak": 0, "off_peak": 0}
    intervals: list[tuple[int, int]] = []
    week = 7 * 24 * 60
    for period in periods:
        if not isinstance(period, dict) or set(period) - {"type", "days", "start", "end"}:
            raise ProtocolError("each period must be an object with type/days/start/end")
        kind = period.get("type")
        if kind not in ("peak", "off_peak"):
            raise ProtocolError("period type must be peak or off_peak")
        counts[kind] += 1
        if counts[kind] > 8:
            raise ProtocolError("at most eight periods of each type are allowed")
        days = period.get("days", list(TIME_PERIOD_DAYS))
        if not isinstance(days, list) or not days or any(day not in TIME_PERIOD_DAYS for day in days):
            raise ProtocolError("days must be mon..sun")
        if len(set(days)) != len(days):
            raise ProtocolError("days must not repeat")
        start = _minutes(period.get("start"))
        end = _minutes(period.get("end"))
        if start == end:
            raise ProtocolError("start and end must differ")
        ordered = [day for day in TIME_PERIOD_DAYS if day in days]
        mask = sum(1 << TIME_PERIOD_DAYS.index(day) for day in ordered)
        canonical.append(
            (
                (1 if kind == "peak" else 2, start, end, mask),
                {"type": kind, "days": ordered, "start": period["start"], "end": period["end"]},
            )
        )
        for day in ordered:
            base = TIME_PERIOD_DAYS.index(day) * 1440
            stop = base + end + (1440 if end < start else 0)
            if stop > week:
                intervals.append((base + start, week))
                intervals.append((0, stop - week))
            else:
                intervals.append((base + start, stop))
    if not allow_overlap:
        intervals.sort()
        for previous, current in zip(intervals, intervals[1:]):
            if current[0] < previous[1]:
                raise ProtocolError("periods must not overlap")
    return [period for _, period in sorted(canonical, key=lambda item: item[0])]


def parse_time_periods(value: bytes) -> list[dict[str, object]]:
    """Decode the tariff list from a key 0x16 record."""
    periods: list[dict[str, object]] = []
    for record in parse_tlvs(value, strict=True):
        row = record.value
        if len(row) != 10:
            raise ProtocolError("time-period rows must be exactly ten bytes")
        if row[0] not in (1, 2) or row[1] not in (1, 2):
            raise ProtocolError("unknown period type or repetition")
        mask = int.from_bytes(row[2:6], "little")
        days = list(TIME_PERIOD_DAYS) if row[1] == 1 else [
            day for index, day in enumerate(TIME_PERIOD_DAYS) if mask >> index & 1
        ]
        periods.append(
            {
                "type": "peak" if row[0] == 1 else "off_peak",
                "days": days,
                "start": f"{row[6]:02d}:{row[7]:02d}",
                "end": f"{row[8]:02d}:{row[9]:02d}",
            }
        )
    return normalize_time_periods(periods, allow_overlap=True)


def build_time_periods_value(periods: object) -> bytes:
    """Build the nested 0x16 record used by SET."""
    value = bytearray()
    for period in normalize_time_periods(periods):
        mask = sum(1 << TIME_PERIOD_DAYS.index(day) for day in period["days"])
        start = _minutes(period["start"])
        end = _minutes(period["end"])
        row = bytes((1 if period["type"] == "peak" else 2, 1 if mask == 0x7F else 2))
        row += mask.to_bytes(4, "little")
        row += bytes((*divmod(start, 60), *divmod(end, 60)))
        value += bytes((KEY_TIME_PERIODS, 0, 10, 0)) + row
    return bytes(value)


# --- SET payload builders --------------------------------------------------
def _row_from(bytes_row: bytes) -> bytes:
    """Wrap one port row body as an app SET record."""
    return KEY_POWER_SWITCH.to_bytes(2, "little") + len(bytes_row).to_bytes(2, "little") + bytes_row


def build_port_switch_value(rows: list[dict[str, int]], target: tuple[int, int], enabled: bool) -> bytes:
    """Change one reported port switch, preserving every other row and tail."""
    if not rows:
        raise ProtocolError("no reported port switches to edit")
    state = 1 if enabled else 2
    out = bytearray()
    matched = False
    for row in rows:
        body = bytearray(row["row"])
        if (row["type"], row["seq"]) == target:
            body[2] = state
            matched = True
        out += _row_from(bytes(body))
    if not matched:
        raise ProtocolError(f"port {target} is not reported by the station")
    return bytes(out)


def build_charge_limits_value(limits: dict[str, int], *, recharge: int | None = None, discharge: int | None = None) -> bytes:
    """Rebuild the 24-byte limits record with only the requested change."""
    new_recharge = limits["recharge_limit"] if recharge is None else recharge
    new_discharge = limits["discharge_limit"] if discharge is None else discharge
    if not limits["recharge_limit_min"] <= new_recharge <= limits["recharge_limit_max"]:
        raise ProtocolError("recharge limit is outside the reported bounds")
    if not limits["discharge_limit_min"] <= new_discharge <= limits["discharge_limit_max"]:
        raise ProtocolError("discharge limit is outside the reported bounds")
    if new_discharge >= new_recharge:
        raise ProtocolError("discharge limit must stay below the recharge limit")
    return b"".join(
        int(value).to_bytes(4, "little")
        for value in (
            limits["recharge_limit_max"],
            limits["recharge_limit_min"],
            new_recharge,
            limits["discharge_limit_max"],
            limits["discharge_limit_min"],
            new_discharge,
        )
    )


def build_reserve_value(current: bytes, *, enabled: bool | None = None, percent: int | None = None) -> bytes:
    """Change the backup-reserve switch or level, preserving extra bytes."""
    if len(current) < 4:
        raise ProtocolError("reserve record is too short")
    body = bytearray(current)
    if enabled is not None:
        body[1] = 1 if enabled else 2
    if percent is not None:
        if not 0 <= percent <= 100:
            raise ProtocolError("reserve level must be a percentage")
        body[2:4] = int(percent).to_bytes(2, "little")
    return bytes(body)


def build_eco_value(
    current: bytes,
    *,
    mode: str | None = None,
    peak_discharge: bool | None = None,
    off_peak_charge: bool | None = None,
    off_peak_power: int | None = None,
    recharge_power: int | None = None,
    discharge_power: int | None = None,
    power_adjustment: str | None = None,
    auto_resume: bool | None = None,
) -> bytes:
    """Edit the Energy Saver record, preserving every unrelated byte."""
    if len(current) < 86:
        raise ProtocolError("energy-saver record must hold at least 86 bytes")
    body = bytearray(current)
    if mode is not None:
        if mode == "disabled":
            body[1] = 1
        elif mode == "scheduled":
            body[1] = 2
        elif mode == "self_consumption":
            body[1], body[16] = 3, 2
        elif mode == "time_of_use":
            body[1], body[16] = 3, 3
        else:
            raise ProtocolError(f"unknown energy saver mode {mode}")
    if peak_discharge is not None:
        body[2] = 1 if peak_discharge else 2
    if off_peak_charge is not None:
        body[3] = 1 if off_peak_charge else 2
    if off_peak_power is not None:
        if not 0 <= off_peak_power <= 0xFFFFFFFF:
            raise ProtocolError("off-peak power is out of range")
        body[12:16] = int(off_peak_power).to_bytes(4, "little")
    if power_adjustment is not None:
        body[17] = {"automatic": 1, "manual": 2}.get(power_adjustment, 0)
        if not body[17]:
            raise ProtocolError("power adjustment must be automatic or manual")
    if recharge_power is not None:
        body[26:30] = int(recharge_power).to_bytes(4, "little")
    if discharge_power is not None:
        body[38:42] = int(discharge_power).to_bytes(4, "little")
    if auto_resume is not None:
        offset = eco_tail_offset(body)
        if offset is None:
            raise ProtocolError("energy-saver record length does not expose auto resume")
        body[offset + 6] = 1 if auto_resume else 2
    return bytes(body)


def build_display_value(current: bytes, *, device_timeout: int | None = None, screen_timeout: int | None = None, ac_timeout: int | None = None, temperature_unit: str | None = None) -> bytes:
    """Edit the display timeouts / temperature unit record."""
    if len(current) < 8:
        raise ProtocolError("display record is too short")
    body = bytearray(current)
    for offset, value in ((0, device_timeout), (4, screen_timeout), (8, ac_timeout)):
        if value is None:
            continue
        if value < 0 or offset + 4 > len(body):
            raise ProtocolError("display timeout is out of range")
        body[offset : offset + 4] = int(value).to_bytes(4, "little")
    if temperature_unit is not None:
        if len(body) < 13:
            raise ProtocolError("display record does not carry a temperature unit")
        body[12] = {"celsius": 0, "fahrenheit": 1}.get(temperature_unit, 0)
        if temperature_unit not in ("celsius", "fahrenheit"):
            raise ProtocolError("temperature unit must be celsius or fahrenheit")
    return bytes(body)


def build_lamp_value(*, state: str, brightness: int | None = None) -> bytes:
    """Build a lamp record: state, brightness, then the reported floor and ceiling."""
    if state not in ("off", "on", "sos"):
        raise ProtocolError("lamp state must be off, on or sos")
    level = 100 if brightness is None else int(brightness)
    if not 1 <= level <= 100:
        raise ProtocolError("lamp brightness must be 1-100")
    return bytes(({"off": 1, "on": 2, "sos": 3}[state], level, 10, 100))


# --- car charger editing ---------------------------------------------------
_CAR_NUMBER_FIELDS = {
    "recharge_power_w": ("p_from_car", 1),
    "charge_power_w": ("p_to_car", 1),
    "minimum_voltage_v": ("v_from_car", 100),
    "charge_voltage_v": ("v_to_car", 100),
    "auto_voltage_v": ("v_auto", 100),
}


def edit_car_charger_value(
    value: bytes,
    identity: tuple[int, int, int],
    *,
    enabled: bool | None = None,
    mode: str | None = None,
    **numbers: float | None,
) -> bytes:
    """Change one car-charger row and preserve every other row byte.

    ``identity`` is ``(interface_type, seq, accessory_type)``. Exactly one of
    ``enabled``, ``mode`` or a single numeric setting may be given.
    """
    changed = sum(
        setting is not None for setting in (enabled, mode)
    ) + sum(value is not None for value in numbers.values())
    if changed != 1:
        raise ProtocolError("change exactly one car-charger setting at a time")
    if unknown := set(numbers) - set(_CAR_NUMBER_FIELDS):
        raise ProtocolError(f"unknown car-charger setting {sorted(unknown)[0]}")

    records = parse_tlvs(value, strict=True)
    target: dict[str, int] | None = None
    target_index = -1
    for index, record in enumerate(records):
        row = record.value
        if len(row) < 65:
            continue
        if (row[0], row[1], row[2]) == identity:
            target, target_index = parse_car_chargers(build_tlv(record.tag, row))[0], index
            break
    if target is None:
        raise ProtocolError("car charger is not reported by the station")

    offset: int
    replacement: bytes
    if enabled is not None:
        offset, replacement = 3, bytes((1 if enabled else 2,))
    elif mode is not None:
        if mode not in CAR_CHARGER_MODES.values():
            raise ProtocolError("car charger mode must be auto, recharge or charge")
        if target["switch"] != 1:
            raise ProtocolError("enable the car charger before changing its mode")
        offset = 4
        replacement = bytes(next(key for key, val in CAR_CHARGER_MODES.items() if val == mode))
    else:
        ((name, number),) = [(key, val) for key, val in numbers.items() if val is not None]
        field, scale = _CAR_NUMBER_FIELDS[name]
        if target["switch"] != 1:
            raise ProtocolError("enable the car charger before editing its settings")
        maximum, minimum = target[f"{field}_max"], target[f"{field}_min"]
        raw = int(round(float(number) * scale))
        if maximum == 0 or not minimum <= raw <= maximum:
            raise ProtocolError("value is outside the station's reported bounds")
        offset = 5 + CAR_CHARGER_FIELDS.index(field) * 12 + 8
        replacement = raw.to_bytes(4, "little")

    out = bytearray()
    for index, record in enumerate(records):
        body = bytearray(record.value)
        if index == target_index:
            body[offset : offset + len(replacement)] = replacement
        out += build_tlv(record.tag, bytes(body))
    return bytes(out)
