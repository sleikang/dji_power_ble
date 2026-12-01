"""Constants for the DJI Power BLE integration.

All protocol constants below were recovered from the DJI Home 1.7.5 APK
(`lib/arm64-v8a/libapp.so`, Flutter AOT snapshot) and cross-checked against
public DJI DUML documentation. See docs/protocol.md for the evidence trail.
"""

from __future__ import annotations

DOMAIN = "dji_power_ble"

MANUFACTURER = "DJI"

# --- GATT layouts -----------------------------------------------------------
# The app ships two BLE-UART profiles and picks whichever the station exposes.
# uuid16("a002") -> 0000a002-0000-1000-8000-00805f9b34fb
UUID16_BASE = "0000%s-0000-1000-8000-00805f9b34fb"

# (service, write, notify, write_without_response)
GATT_LAYOUTS: tuple[tuple[str, str, str, bool], ...] = (
    (UUID16_BASE % "a002", UUID16_BASE % "c304", UUID16_BASE % "c305", False),
    (UUID16_BASE % "fff0", UUID16_BASE % "fff5", UUID16_BASE % "fff4", True),
)
CCCD_UUID = UUID16_BASE % "2902"

# --- DUML / V1 message framing ---------------------------------------------
APP_ADDRESS = 0x02
POWER_ADDRESS = 0xAB
POWER_COMMAND_SET = 0x5A

# Byte 8 = pack<<7 | ack<<5 | encryption(3 bits)
PACK_REQUEST = 0
PACK_RESPONSE = 1
ACK_NONE = 0
ACK_BEFORE = 1
ACK_AFTER = 2
ENC_NONE = 0
ENC_AES128 = 1
ENC_AES192 = 6
ENC_AES256 = 7

# Transport attribute byte the app uses per model family.
REQUEST_ATTR_PLAIN = 0x20       # ack-before, plaintext
REQUEST_ATTR_LEGACY_AES = 0x26  # ack-before, AES-256 payload (original Power 1000)
RESPONSE_ATTR_PLAIN = 0x80
RESPONSE_ATTR_LEGACY_AES = 0x86
PUSH_ATTR_LEGACY_AES = 0x06
ENCRYPTION_MASK = 0x07

# --- Power command ids (command set 0x5A) ----------------------------------
CMD_AUTH = 0x6A        # bind / local authentication
CMD_GET = 0x60         # keyed configuration GET / subscribe
CMD_REPORT = 0x61      # battery + power telemetry push
CMD_SETTINGS = 0x62    # keyed configuration snapshot push (needs ACK)
CMD_SET = 0x63         # keyed configuration SET
CMD_HMS = 0x66         # health management system report

AUTH_START_BIND = 0x00
AUTH_CHECK_SECRET = 0x01

# --- Keyed configuration keys ----------------------------------------------
KEY_BASE_INFO = 0x00
KEY_EXPANSION = 0x01
KEY_NETWORK = 0x02
KEY_PARALLEL = 0x03
KEY_ACCESSORIES = 0x04
KEY_CHARGE_LIMITS = 0x05
KEY_ENERGY_STORAGE = 0x06
KEY_CAR_CHARGERS = 0x0A
KEY_DISPLAY = 0x0C
KEY_POWER_SWITCH = 0x0D
KEY_RULES = 0x0E
KEY_TIMEZONE = 0x15
KEY_TIME_PERIODS = 0x16
KEY_ECO_MODE = 0x18
KEY_LAMP = 0x1B

# Keys read while connecting.
INITIAL_KEYS = (
    KEY_BASE_INFO,
    KEY_NETWORK,
    KEY_CHARGE_LIMITS,
    KEY_ENERGY_STORAGE,
    KEY_DISPLAY,
    KEY_POWER_SWITCH,
    KEY_RULES,
    KEY_TIMEZONE,
    KEY_LAMP,
)

# Broader settings request the app issues after initialisation.
DISCOVERY_KEYS = (
    0x00, 0x02, 0x03, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0A, 0x0B,
    0x0C, 0x0D, 0x0E, 0x15, 0x16, 0x18, 0x19, 0x1B, 0x1C, 0x1D,
    0x1E, 0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
)

# Client rules record DJI Home sends with every SET (0x0E).
CLIENT_RULES_TEXT = "1e00efffff3f"
CLIENT_RULES_VALUE = (len(CLIENT_RULES_TEXT) // 2).to_bytes(2, "little") + (
    CLIENT_RULES_TEXT.encode("ascii")
)

# Station rules that gate optional features in the app.
RULE_AUTO_CAR_THRESHOLD = 0
RULE_ENERGY_SAVER = 5
RULE_GRID_TIED = 6
RULE_PORT_SWITCH = 11
RULE_AUTO_RESUME = 17
RULE_FULL_PORT_LIST_WRITE = 21

# --- Models ----------------------------------------------------------------
MANUFACTURER_ID = 0x08AA
MODEL_NAMES = {
    0x91: "DJI Power 1000",
    0x94: "DJI Power 2000",
    0x97: "DJI Power 1000 V2",
    0x98: "DJI Power 1000 Mini",
    0x9E: "DJI Power Auro 2000 Elite",
}
# The original Power 1000 wraps payloads in a fixed AES-256-CBC transport.
LEGACY_ENCRYPTED_MODELS = frozenset({0x91})
LEGACY_TRANSPORT_KEY = bytes.fromhex(
    "c2ffbc72909d78a160082c3c256e28365899c3d374fc3e6078ea7fbf533fdf29"
)
LEGACY_TRANSPORT_IV = bytes.fromhex("bf85b37e2b370a4ab754768d04e6e3d6")

# --- Interface / group enums ----------------------------------------------
INTERFACE_TYPES = {
    1: "power",
    2: "ac",
    3: "usb_a",
    4: "usb_c",
    5: "sdc",
    6: "sdc_lite",
    7: "cigarette",
    8: "xt60",
}
# Reverse lookup so telemetry rows (which carry the interface name) and
# configuration rows (which carry the interface code) can be matched up.
INTERFACE_TYPE_CODES = {name: code for code, name in INTERFACE_TYPES.items()}

GROUP_TYPES = {1: "power", 2: "ac", 3: "usb", 4: "sdc", 5: "cigarette", 6: "xt60"}

# Port switch rows: type -> port family name
PORT_SWITCH_TYPES = {
    2: "ac",
    3: "usb_a",
    4: "usb_c",
    5: "sdc",
    6: "sdc_lite",
    7: "cigarette",
    8: "xt60",
}

ACCESSORY_TYPES = {
    1: "car_power_outlet_cable",
    2: "solar_adapter_mppt",
    3: "car_charger_1kw",
    4: "car_charger_1p8kw",
    5: "poe_cable",
}

ACCESSORY_INPUT_FORMS = {1: "solar", 2: "car", 3: "grid"}

CAR_CHARGER_FIELDS = ("p_from_car", "p_to_car", "v_from_car", "v_to_car", "v_auto")
CAR_CHARGER_MODES = {1: "auto", 2: "recharge", 3: "charge"}
CAR_CHARGER_SWITCH = {1: True, 2: False}

TIME_PERIOD_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
METER_PHASES = {1: "a", 2: "b", 3: "ab", 4: "c", 7: "abc"}

ENERGY_SAVER_MODES = ("disabled", "scheduled", "self_consumption", "time_of_use")
GRID_TIED_MODES = ("self_consumption", "time_of_use")

# --- Helpers ---------------------------------------------------------------
def normalise_address(value: str | None) -> str | None:
    """Return a BLE address in one canonical form (upper case, colon separated)."""
    if not value:
        return None
    address = value.strip().replace("_", ":").replace("-", ":")
    return address.upper() if address else None


# --- Runtime tuning --------------------------------------------------------
DEFAULT_POLL_INTERVAL = 30      # seconds between configuration polls
DEFAULT_TELEMETRY_TIMEOUT = 10  # seconds to wait for a 0x61 push after connect
REQUEST_TIMEOUT = 8             # seconds for a request/response exchange
DISCONNECT_AFTER_FAILURES = 3
