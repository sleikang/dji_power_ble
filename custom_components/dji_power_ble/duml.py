"""DJI DUML / V1 message frame codec for the Power station BLE link.

Frame layout (little endian unless noted):

    0     0x55                          magic
    1     length & 0xFF                  total frame length, low 8 bits
    2     (length >> 8 & 0x03) | ver<<2   length high 2 bits + version 6 bits
    3     CRC-8 over bytes 0..2          header checksum
    4     sender                         source address (app = 0x02)
    5     receiver                       destination address (station = 0xAB)
    6..7  sequence (16 bit LE)           matches responses to requests
    8     attributes                     pack<<7 | ack<<5 | encryption (3 bits)
    9     command set                    always 0x5A for DJI Power
    10    command id
    11..  payload
    last  CRC-16 (LE) over the whole frame except the CRC itself
"""

from __future__ import annotations

import dataclasses
import re

from .const import (
    APP_ADDRESS,
    ENCRYPTION_MASK,
    LEGACY_TRANSPORT_IV,
    LEGACY_TRANSPORT_KEY,
    MANUFACTURER_ID,
    MODEL_NAMES,
)


class ProtocolError(ValueError):
    """A DUML frame or DJI Power payload is malformed."""


def crc8(data: bytes, initial: int = 0x77) -> int:
    """Return the DUML header CRC-8 (reflected 0x8C, init 0x77)."""
    value = initial
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ 0x8C if value & 1 else value >> 1
    return value


def crc16(data: bytes, initial: int = 0x3692) -> int:
    """Return the DUML frame CRC-16 (reflected 0x8408, init 0x3692)."""
    value = initial
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ 0x8408 if value & 1 else value >> 1
    return value


def encrypt_legacy(payload: bytes) -> bytes:
    """Encrypt a payload for the original Power 1000 (AES-256-CBC + PKCS7)."""
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    padder = padding.PKCS7(128).padder()
    padded = padder.update(payload) + padder.finalize()
    encryptor = Cipher(
        algorithms.AES(LEGACY_TRANSPORT_KEY), modes.CBC(LEGACY_TRANSPORT_IV)
    ).encryptor()
    return encryptor.update(padded) + encryptor.finalize()


def decrypt_legacy(payload: bytes) -> bytes:
    """Decrypt a payload from the original Power 1000."""
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    if not payload or len(payload) % 16:
        raise ProtocolError("encrypted payload must contain complete AES blocks")
    decryptor = Cipher(
        algorithms.AES(LEGACY_TRANSPORT_KEY), modes.CBC(LEGACY_TRANSPORT_IV)
    ).decryptor()
    padded = decryptor.update(payload) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    try:
        return unpadder.update(padded) + unpadder.finalize()
    except ValueError as error:
        raise ProtocolError("invalid encrypted payload padding") from error


@dataclasses.dataclass(frozen=True, slots=True)
class DumlPacket:
    """One decoded DUML V1 frame."""

    source: int
    destination: int
    sequence: int
    attributes: int
    command_set: int
    command_id: int
    payload: bytes
    version: int = 1

    @property
    def encryption(self) -> int:
        """Cipher id carried in the attribute byte."""
        return self.attributes & ENCRYPTION_MASK

    @property
    def is_response(self) -> bool:
        """Whether the response bit is set."""
        return bool(self.attributes & 0x80)

    @property
    def is_encrypted(self) -> bool:
        """Whether the payload must be decrypted before parsing."""
        return self.encryption != 0

    def encode(self) -> bytes:
        """Serialise and checksum this frame."""
        for name in ("source", "destination", "attributes", "command_set", "command_id"):
            if not 0 <= getattr(self, name) <= 0xFF:
                raise ProtocolError(f"{name} must fit in 8 bits")
        if not 0 <= self.sequence <= 0xFFFF:
            raise ProtocolError("sequence must fit in 16 bits")

        body = bytes((self.source, self.destination))
        body += self.sequence.to_bytes(2, "little")
        body += bytes((self.attributes, self.command_set, self.command_id))
        body += self.payload
        length = len(body) + 6
        if length > 0x3FF:
            raise ProtocolError("frame exceeds the DUML 10-bit length field")
        prefix = bytes((0x55, length & 0xFF, ((self.version << 2) | (length >> 8)) & 0xFF))
        frame = prefix + bytes((crc8(prefix),)) + body
        return frame + crc16(frame).to_bytes(2, "little")

    @classmethod
    def decode(cls, frame: bytes) -> DumlPacket:
        """Validate and decode one complete frame."""
        if len(frame) < 13:
            raise ProtocolError("frame is too short")
        if frame[0] != 0x55:
            raise ProtocolError("invalid magic byte")
        length = frame[1] | ((frame[2] & 0x03) << 8)
        if length != len(frame):
            raise ProtocolError("declared length mismatch")
        if frame[3] != crc8(frame[:3]):
            raise ProtocolError("bad header CRC-8")
        if frame[-2:] != crc16(frame[:-2]).to_bytes(2, "little"):
            raise ProtocolError("bad frame CRC-16")
        return cls(
            source=frame[4],
            destination=frame[5],
            sequence=int.from_bytes(frame[6:8], "little"),
            attributes=frame[8],
            command_set=frame[9],
            command_id=frame[10],
            payload=frame[11:-2],
            version=frame[2] >> 2,
        )


class DumlStream:
    """Reassemble frames from GATT notifications that split at any byte."""

    def __init__(self, decrypt=None) -> None:
        self._buffer = bytearray()
        self._decrypt = decrypt

    def clear(self) -> None:
        """Drop buffered partial data (called on every reconnect)."""
        self._buffer.clear()

    def feed(self, chunk: bytes | bytearray) -> list[DumlPacket]:
        """Add one notification chunk and return every complete valid frame."""
        self._buffer.extend(chunk)
        return self._extract()

    def _extract(self) -> list[DumlPacket]:
        packets: list[DumlPacket] = []
        buffer = self._buffer
        while buffer:
            start = buffer.find(0x55)
            if start < 0:
                buffer.clear()
                break
            if start:
                del buffer[:start]
            if len(buffer) < 4:
                break
            length = buffer[1] | ((buffer[2] & 0x03) << 8)
            if length < 13 or length > 0x3FF:
                del buffer[0]
                continue
            # Validate the header CRC before waiting for the whole frame, so a
            # stray 0x55 in noise cannot swallow the real frames behind it.
            if crc8(bytes(buffer[:3])) != buffer[3]:
                del buffer[0]
                continue
            if len(buffer) < length:
                break
            frame = bytes(buffer[:length])
            try:
                packet = DumlPacket.decode(frame)
            except ProtocolError:
                del buffer[0]
                continue
            del buffer[:length]
            if packet.is_encrypted and self._decrypt is not None:
                try:
                    packet = dataclasses.replace(
                        packet,
                        payload=self._decrypt(packet.payload),
                        attributes=packet.attributes & ~ENCRYPTION_MASK,
                    )
                except ProtocolError:
                    continue
            packets.append(packet)
        return packets


def build_frame(command_id: int, payload: bytes, *, sequence: int, attributes: int) -> bytes:
    """Build an app->station request frame."""
    return DumlPacket(
        source=APP_ADDRESS,
        destination=0xAB,
        sequence=sequence,
        attributes=attributes,
        command_set=0x5A,
        command_id=command_id,
        payload=payload,
    ).encode()


def build_response(packet: DumlPacket, payload: bytes, *, attributes: int) -> bytes:
    """Build a response with reversed addresses, used to acknowledge 0x62 pushes."""
    return DumlPacket(
        source=packet.destination,
        destination=packet.source,
        sequence=packet.sequence,
        attributes=attributes,
        command_set=packet.command_set,
        command_id=packet.command_id,
        payload=payload,
    ).encode()


# --- Model discovery --------------------------------------------------------
_UNMODELED = re.compile(r"DJI Power \(0x([0-9A-Fa-f]{2})\)")
_NAME_MODELS = (
    ("Power1000Mini-", 0x98),
    ("DJIPower1000V2-", 0x97),
    ("DJIPower2000-", 0x94),
)


def model_code_from_manufacturer_data(data: bytes | None) -> int | None:
    """Return the station model code from manufacturer data (id 0x08AA).

    DJI Home puts the model code in the first byte; the second byte carries
    status flags (bit 4 = bound) and the rest may hold the BLE MAC address.
    """
    if not data:
        return None
    code = data[0]
    return code if code in MODEL_NAMES else None


def model_from_name(name: str | None) -> int | None:
    """Fallback model detection for proxies that strip manufacturer data."""
    if not name:
        return None
    for prefix, code in _NAME_MODELS:
        if name.startswith(prefix):
            return code
    if match := _UNMODELED.fullmatch(name):
        code = int(match.group(1), 16)
        return code if code in MODEL_NAMES else None
    return None


def model_name(code: int | None) -> str:
    """Human readable model name."""
    if code is None:
        return "DJI Power"
    return MODEL_NAMES.get(code, f"DJI Power (0x{code:02X})")


def manufacturer_id() -> int:
    """Manufacturer id used in the bluetooth matcher."""
    return MANUFACTURER_ID
