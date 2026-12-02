"""BLE transport for DJI Power stations (DUML over the app's GATT profile)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from bleak import BleakClient, BleakError
from bleak.backends.device import BLEDevice
from bleak_retry_connector import close_stale_connections_by_address, establish_connection

from .const import (
    CMD_AUTH,
    CMD_GET,
    CMD_HMS,
    CMD_REPORT,
    CMD_SET,
    CMD_SETTINGS,
    DISCOVERY_KEYS,
    GATT_LAYOUTS,
    INITIAL_KEYS,
    LEGACY_ENCRYPTED_MODELS,
    REQUEST_ATTR_LEGACY_AES,
    REQUEST_ATTR_PLAIN,
    REQUEST_TIMEOUT,
    RESPONSE_ATTR_LEGACY_AES,
    RESPONSE_ATTR_PLAIN,
)
from .duml import (
    DumlPacket,
    DumlStream,
    ProtocolError,
    build_frame,
    build_response,
    decrypt_legacy,
    encrypt_legacy,
)
from .protocol import (
    build_get_payload,
    build_set_payload,
    parse_keyed_snapshot,
    parse_report,
    parse_set_ack,
    parse_status,
)

AUTH_ATTEMPTS = 2

_LOGGER = logging.getLogger(__name__)


class DjiPowerError(Exception):
    """Base error for the BLE client."""


class DjiPowerAuthError(DjiPowerError):
    """The station rejected the pair key."""


class DjiPowerConnectionError(DjiPowerError):
    """The BLE link could not be established."""


class DjiPowerClient:
    """One BLE session with a DJI Power station."""

    def __init__(
        self,
        address: str,
        *,
        pair_key: str,
        model_code: int | None,
        name: str | None = None,
        sn: str | None = None,
        ble_device: BLEDevice | None = None,
    ) -> None:
        self.address = address
        self.name = name
        self.sn = sn
        self.model_code = model_code
        self.pair_key = pair_key.encode("ascii")
        self._ble_device = ble_device
        self._client: BleakClient | None = None
        self._write_uuid: str | None = None
        self._notify_uuid: str | None = None
        self._write_without_response = False
        self._stream = DumlStream(self._decrypt_if_needed)
        self._sequence = 0x1000
        self._pending: dict[int, asyncio.Future[DumlPacket]] = {}
        self._listeners: list[Callable[[dict[str, Any]], None]] = []
        self._hms_listeners: list[Callable[[str], None]] = []
        self._lock = asyncio.Lock()
        self._ack_tasks: set[asyncio.Task[None]] = set()

    # -- model helpers -----------------------------------------------------
    @property
    def is_legacy_encrypted(self) -> bool:
        """Whether this model wraps payloads in the fixed AES transport."""
        return self.model_code in LEGACY_ENCRYPTED_MODELS

    @property
    def request_attributes(self) -> int:
        """Attribute byte for outgoing requests."""
        return REQUEST_ATTR_LEGACY_AES if self.is_legacy_encrypted else REQUEST_ATTR_PLAIN

    @property
    def response_attributes(self) -> int:
        """Attribute byte for acknowledgements we send."""
        return RESPONSE_ATTR_LEGACY_AES if self.is_legacy_encrypted else RESPONSE_ATTR_PLAIN

    def _decrypt_if_needed(self, payload: bytes) -> bytes:
        if self.is_legacy_encrypted:
            return decrypt_legacy(payload)
        raise ProtocolError("unexpected encrypted payload")

    # -- listeners ---------------------------------------------------------
    def add_listener(self, callback: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        """Register a state callback; returns an unsubscribe function."""
        self._listeners.append(callback)

        def _remove() -> None:
            if callback in self._listeners:
                self._listeners.remove(callback)

        return _remove

    def add_hms_listener(self, callback: Callable[[str], None]) -> None:
        """Register a callback for raw HMS reports."""
        self._hms_listeners.append(callback)

    def _publish(self, update: dict[str, Any]) -> None:
        for listener in list(self._listeners):
            try:
                listener(update)
            except Exception:  # noqa: BLE001 - a listener bug must not kill the link
                _LOGGER.exception("DJI Power state listener failed")

    # -- connection --------------------------------------------------------
    @property
    def is_connected(self) -> bool:
        """Whether the GATT link is up."""
        return self._client is not None and self._client.is_connected

    def set_ble_device(self, device: BLEDevice) -> None:
        """Update the cached device after a fresh advertisement."""
        self._ble_device = device

    async def async_connect(self) -> None:
        """Connect, select the GATT layout, subscribe and authenticate."""
        if self.is_connected:
            return
        await close_stale_connections_by_address(self.address)
        # establish_connection() only accepts a BLEDevice: on Linux it probes
        # already-connected devices via device.details, so handing it a bare
        # MAC string raises AttributeError instead of a BleakError.
        device = self._ble_device
        if device is None:
            raise DjiPowerConnectionError(
                f"{self.address} has not been seen by any Bluetooth adapter yet"
            )
        try:
            client = await establish_connection(
                BleakClient,
                device,
                self.name or self.address,
                disconnected_callback=self._on_disconnect,
                max_attempts=2,
            )
        except DjiPowerConnectionError:
            raise
        except Exception as error:
            raise DjiPowerConnectionError(str(error)) from error
        self._client = client
        self._stream.clear()
        self._select_gatt_layout()
        await client.start_notify(self._notify_uuid, self._on_notify)
        try:
            await self._authenticate()
        except Exception:
            await self.async_disconnect()
            raise

    def _select_gatt_layout(self) -> None:
        """Pick the first GATT layout the station actually exposes."""
        available = {service.uuid.lower() for service in self._client.services}
        for service_uuid, write_uuid, notify_uuid, no_response in GATT_LAYOUTS:
            if service_uuid in available:
                self._write_uuid = write_uuid
                self._notify_uuid = notify_uuid
                self._write_without_response = no_response
                _LOGGER.debug("%s: using GATT layout %s", self.address, service_uuid)
                return
        raise DjiPowerConnectionError(
            f"{self.address} exposes neither the a002 nor the fff0 GATT layout"
        )

    def _on_disconnect(self, _client: BleakClient) -> None:
        _LOGGER.debug("%s: disconnected", self.address)
        for future in self._pending.values():
            if not future.done():
                future.set_exception(DjiPowerConnectionError("link lost"))

    async def async_reconnect(self) -> None:
        """Drop the link and re-run the handshake from scratch."""
        await self.async_disconnect()
        await asyncio.sleep(0.5)
        await self.async_connect()

    async def async_disconnect(self) -> None:
        """Tear the link down."""
        client, self._client = self._client, None
        if client is None:
            return
        try:
            if client.is_connected and self._notify_uuid:
                await client.stop_notify(self._notify_uuid)
        except (BleakError, EOFError):
            pass
        try:
            await client.disconnect()
        except (BleakError, EOFError):
            pass

    # -- packet plumbing ---------------------------------------------------
    def _next_sequence(self) -> int:
        self._sequence = self._sequence + 1 if self._sequence < 0xFFFE else 0x1000
        return self._sequence

    def _on_notify(self, _char: Any, data: bytearray) -> None:
        for packet in self._stream.feed(bytes(data)):
            self._handle_packet(packet)

    def _handle_packet(self, packet: DumlPacket) -> None:
        if packet.is_response and packet.sequence in self._pending:
            future = self._pending[packet.sequence]
            if not future.done():
                future.set_result(packet)
            return
        if packet.command_set != 0x5A:
            return
        if packet.command_id == CMD_SETTINGS and packet.attributes & 0x40:
            # The station asks the app to confirm it received the settings push.
            task = asyncio.get_running_loop().create_task(self._acknowledge(packet))
            self._ack_tasks.add(task)
            task.add_done_callback(self._ack_tasks.discard)
        try:
            if packet.command_id == CMD_REPORT:
                self._publish(parse_report(packet.payload))
            elif packet.command_id == CMD_SETTINGS:
                self._publish(parse_keyed_snapshot(packet.payload))
            elif packet.command_id == CMD_HMS:
                raw = packet.payload.hex()
                for listener in list(self._hms_listeners):
                    listener(raw)
        except ProtocolError as error:
            _LOGGER.debug("%s: bad push 0x%02X: %s", self.address, packet.command_id, error)

    async def _acknowledge(self, packet: DumlPacket) -> None:
        client = self._client
        if client is None or not client.is_connected or not self._write_uuid:
            return
        frame = build_response(packet, b"\x01", attributes=self.response_attributes)
        try:
            await client.write_gatt_char(self._write_uuid, frame, response=True)
        except (BleakError, EOFError):
            _LOGGER.debug("%s: failed to acknowledge settings push", self.address)

    async def async_request(
        self, command_id: int, payload: bytes, *, timeout: float = REQUEST_TIMEOUT
    ) -> bytes:
        """Send a request and return its decrypted payload."""
        async with self._lock:
            client = self._client
            if client is None or not client.is_connected or not self._write_uuid:
                raise DjiPowerConnectionError("not connected")
            sequence = self._next_sequence()
            attributes = self.request_attributes
            body = payload
            if self.is_legacy_encrypted:
                body = encrypt_legacy(payload)
            frame = build_frame(command_id, body, sequence=sequence, attributes=attributes)
            future: asyncio.Future[DumlPacket] = asyncio.get_running_loop().create_future()
            self._pending[sequence] = future
            try:
                await client.write_gatt_char(
                    self._write_uuid, frame, response=not self._write_without_response
                )
                async with asyncio.timeout(timeout):
                    packet = await future
            except TimeoutError as error:
                raise DjiPowerError(f"timeout waiting for command 0x{command_id:02X}") from error
            except (BleakError, EOFError) as error:
                raise DjiPowerConnectionError(str(error)) from error
            finally:
                self._pending.pop(sequence, None)
                if not future.done():
                    future.cancel()
            return packet.payload

    # -- authentication ----------------------------------------------------
    async def _authenticate(self) -> None:
        """Run the local bind handshake (0x6A startBind / checkSecretKey)."""
        last_status = b""
        for attempt in range(AUTH_ATTEMPTS):
            reply = await self.async_request(CMD_AUTH, bytes((0x00,)))
            if len(reply) < 5 or reply[0] != 0x00:
                raise DjiPowerAuthError("station returned an invalid authentication challenge")
            material = reply[1:5] + self.pair_key + b"\x00"
            result = await self.async_request(CMD_AUTH, bytes((0x01,)) + material)
            if result[:1] == b"\x00":
                _LOGGER.debug("%s: authenticated", self.address)
                return
            last_status = result[:1]
            if last_status == b"\x03" and attempt + 1 < AUTH_ATTEMPTS:
                _LOGGER.debug(
                    "%s: auth status 03, retrying with a fresh challenge", self.address
                )
                await asyncio.sleep(0.3)
                continue
            break
        status = last_status.hex() or "missing"
        raise DjiPowerAuthError(
            f"station rejected the pair key (status {status}); "
            "状态 03 多数不是 key 错，而是电源长时间运行后的状态问题——"
            "请把电源完全断电（拔掉所有输入、长按电源键到屏幕全灭）再开机，"
            "并确保手机上的 DJI Home 没有连在这台设备上"
        )

    # -- state -------------------------------------------------------------
    async def async_read_keys(self, *keys: int, timeout: float = REQUEST_TIMEOUT) -> dict[str, Any]:
        """Read one or more keyed configuration keys."""
        payload = await self.async_request(CMD_GET, build_get_payload(keys), timeout=timeout)
        if (status := parse_status(payload)) not in (0, 2):
            raise DjiPowerError(f"GET returned status {status}")
        return parse_keyed_snapshot(payload)

    async def async_initialise(self) -> dict[str, Any]:
        """Read the connection-time configuration snapshot."""
        return await self.async_read_keys(*INITIAL_KEYS)

    async def async_discover(self) -> dict[str, Any]:
        """Read the broader settings request the app issues after setup."""
        keys = [key for key in DISCOVERY_KEYS if key not in INITIAL_KEYS]
        if not keys:
            return {}
        return await self.async_read_keys(*keys, timeout=REQUEST_TIMEOUT * 2)

    async def async_write(self, entries: list[tuple[int, bytes]]) -> None:
        """Send one keyed SET and verify every per-key status."""
        reply = await self.async_request(CMD_SET, build_set_payload(entries))
        parse_set_ack(reply, [key for key, _ in entries])
