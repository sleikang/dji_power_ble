"""Data coordination for DJI Power stations."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from homeassistant.components.bluetooth import async_ble_device_from_address
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import (
    DjiPowerAuthError,
    DjiPowerClient,
    DjiPowerConnectionError,
    DjiPowerError,
)
from .const import (
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    INTERFACE_TYPE_CODES,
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
    PORT_SWITCH_TYPES,
)
from .inventory import EntityInventory
from .protocol import (
    build_charge_limits_value,
    build_display_value,
    build_eco_value,
    build_lamp_value,
    build_port_switch_value,
    build_reserve_value,
    build_time_periods_value,
    eco_tail_offset,
)

_LOGGER = logging.getLogger(__name__)

FAST_KEYS = (KEY_CHARGE_LIMITS, KEY_ENERGY_STORAGE, KEY_DISPLAY, KEY_POWER_SWITCH, KEY_RULES, KEY_ECO_MODE, KEY_LAMP)
SLOW_KEYS = (KEY_BASE_INFO, KEY_NETWORK, KEY_TIMEZONE, KEY_TIME_PERIODS, KEY_EXPANSION, KEY_ACCESSORIES, KEY_CAR_CHARGERS)
SLOW_EVERY = 4


class DjiPowerCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Poll configuration and merge pushed telemetry into one state dict."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: DjiPowerClient,
        scan_interval: int = DEFAULT_POLL_INTERVAL,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {client.address}",
            update_interval=timedelta(seconds=scan_interval),
        )
        self.client = client
        self.inventory = EntityInventory(hass, entry.entry_id)
        self._seen_support: set[str] = set()
        self._unsub = client.add_listener(self._handle_push)
        client.add_hms_listener(self._handle_hms)
        self._poll_count = 0

    async def async_shutdown(self) -> None:
        """Detach listeners and stop the coordinator."""
        self._unsub()
        await super().async_shutdown()

    # -- push handling -----------------------------------------------------
    @staticmethod
    def _support_flags(data: dict[str, Any]) -> set[str]:
        """Hardware blocks and features the given snapshot actually shows."""
        flags: set[str] = set()
        for row in data.get("power_switch_rows") or []:
            if name := PORT_SWITCH_TYPES.get(row.get("type")):
                flags.add(f"port:{name}")
        for interface in data.get("interfaces") or []:
            kind = str(interface.get("type"))
            if kind and kind != "unknown":
                flags.add(f"port:{kind}")
            for accessory in interface.get("accessory_inputs") or []:
                form = accessory.get("form")
                if form and form != "unknown":
                    flags.add(f"accessory:{form}")
        if data.get("station_rules"):
            flags.add("rules")
        for rule in data.get("station_rules") or []:
            flags.add(f"rule:{rule}")
        if data.get("reserve_available"):
            flags.add("reserve")
        if data.get("lamp") is not None:
            flags.add("lamp")
        if data.get("eco_available"):
            flags.add("eco")
        if data.get("meter_phase") is not None:
            flags.add("meter")
        if data.get("charge_limits_valid"):
            flags.add("charge_limit")
        if data.get("expansion_batteries"):
            flags.add("expansion")
        return flags

    def _note(self, data: dict[str, Any]) -> None:
        """Remember what the station showed, so later gaps do not hide it."""
        self._seen_support |= self._support_flags(data)

    def capability(self, name: str) -> bool:
        """Whether the current snapshot shows this hardware block or feature.

        Only used once, right after setup, to decide whether an optional
        control entity should start out hidden.
        """
        return name in self._support_flags(self.data or {})

    def supports(self, name: str) -> bool:
        """Whether the station has ever shown this block or feature.

        Availability is based on this instead of on the latest frame: a rule
        push that failed to parse or an expansion-pack list that is momentarily
        empty must not turn an entity unavailable and then available again.
        """
        return name in self._seen_support

    # -- dynamic hardware --------------------------------------------------
    def collect_ports(self) -> set[tuple[int, int]]:
        """Every port the station has: configured, reported, or seen before.

        Port rows only appear in telemetry when something is plugged in, while
        the power-switch configuration lists the port all the time; the union
        (plus the inventory) keeps one stable set of port entities.
        """
        found: set[tuple[int, int]] = set()
        for row in (self.data or {}).get("power_switch_rows") or []:
            code, seq = row.get("type"), row.get("seq")
            if isinstance(code, int) and isinstance(seq, int):
                found.add((code, seq))
        for interface in (self.data or {}).get("interfaces") or []:
            code = INTERFACE_TYPE_CODES.get(str(interface.get("type")))
            seq = interface.get("seq")
            if code is not None and isinstance(seq, int):
                found.add((code, seq))
        for stored in self.inventory.known("ports"):
            code, _, seq = stored.partition(":")
            if code.isdigit() and seq.isdigit():
                found.add((int(code), int(seq)))
        for code, seq in sorted(found):
            self.inventory.remember("ports", f"{code}:{seq}")
        return {identity for identity in found if identity[0] in INTERFACE_TYPES}

    def collect_packs(self) -> dict[str, int]:
        """Expansion packs by serial number, including ones seen before."""
        packs: dict[str, int] = {}
        for pack in (self.data or {}).get("expansion_batteries") or []:
            serial, seq = pack.get("serial_number"), pack.get("seq")
            if serial and isinstance(seq, int):
                packs[str(serial)] = seq
        for stored in self.inventory.known("packs"):
            serial, _, seq = stored.rpartition(":")
            if serial and seq.isdigit():
                packs.setdefault(serial, int(seq))
        for serial, seq in sorted(packs.items()):
            self.inventory.remember("packs", f"{serial}:{seq}")
        return packs

    def collect_car_chargers(self) -> set[tuple[int, int, int]]:
        """Car chargers as (interface type, seq, charger type) triples."""
        found: set[tuple[int, int, int]] = set()
        for charger in (self.data or {}).get("car_chargers") or []:
            found.add((charger["interface_type"], charger["seq"], charger["type"]))
        for stored in self.inventory.known("chargers"):
            parts = stored.split(":")
            if len(parts) == 3 and all(part.isdigit() for part in parts):
                found.add((int(parts[0]), int(parts[1]), int(parts[2])))
        for identity in sorted(found):
            self.inventory.remember("chargers", f"{identity[0]}:{identity[1]}:{identity[2]}")
        return found

    def _handle_push(self, update: dict[str, Any]) -> None:
        merged = dict(self.data or {})
        merged.update(update)
        self._note(merged)
        self.async_set_updated_data(merged)

    def _handle_hms(self, raw: str) -> None:
        merged = dict(self.data or {})
        merged["hms_raw"] = raw
        self.async_set_updated_data(merged)

    # -- polling -----------------------------------------------------------
    async def _async_update_data(self) -> dict[str, Any]:
        try:
            if not self.client.is_connected:
                if (
                    device := async_ble_device_from_address(
                        self.hass, self.client.address, connectable=True
                    )
                ) is not None:
                    self.client.set_ble_device(device)
                await self.client.async_connect()
                self.data = await self.client.async_initialise()
        except DjiPowerAuthError as error:
            raise UpdateFailed(f"authentication failed: {error}") from error
        except (DjiPowerConnectionError, DjiPowerError) as error:
            raise UpdateFailed(str(error)) from error

        keys = list(FAST_KEYS)
        if self._poll_count % SLOW_EVERY == 0:
            keys.extend(SLOW_KEYS)
        self._poll_count += 1
        try:
            update = await self.client.async_read_keys(*keys, timeout=10)
        except DjiPowerAuthError as error:
            raise UpdateFailed(f"authentication failed: {error}") from error
        except (DjiPowerConnectionError, DjiPowerError) as error:
            raise UpdateFailed(str(error)) from error
        merged = dict(self.data or {})
        merged.update(update)
        self._note(merged)
        return merged

    async def async_discover_capabilities(self) -> None:
        """Read the wider app settings request once, ignoring unsupported keys."""
        if not self.client.is_connected:
            return
        try:
            update = await self.client.async_discover()
        except (DjiPowerConnectionError, DjiPowerError) as error:
            _LOGGER.debug("capability discovery failed: %s", error)
            return
        merged = dict(self.data or {})
        merged.update(update)
        self._note(merged)
        self.async_set_updated_data(merged)

    # -- writes ------------------------------------------------------------
    async def _read(self, key: int) -> dict[str, Any]:
        if not self.client.is_connected:
            await self.client.async_connect()
        return await self.client.async_read_keys(key)

    async def _write(self, key: int, value: bytes) -> None:
        await self.client.async_write([(key, value)])
        await self.async_refresh()

    async def async_set_ac(self, enabled: bool) -> None:
        """Switch the main AC output."""
        state = await self._read(KEY_POWER_SWITCH)
        rows = state.get("power_switch_rows") or []
        value = build_port_switch_value(rows, (2, 1), enabled)
        await self._write(KEY_POWER_SWITCH, value)

    async def async_set_port(self, interface_type: int, seq: int, enabled: bool) -> None:
        """Switch one reported port."""
        state = await self._read(KEY_POWER_SWITCH)
        rows = state.get("power_switch_rows") or []
        value = build_port_switch_value(rows, (interface_type, seq), enabled)
        await self._write(KEY_POWER_SWITCH, value)

    async def async_set_charge_limit(self, *, recharge: int | None = None, discharge: int | None = None) -> None:
        """Set the recharge and/or discharge percentage limit."""
        state = await self._read(KEY_CHARGE_LIMITS)
        if not state.get("charge_limits_valid"):
            raise DjiPowerError("station did not report usable charge limits")
        limits = {key: state[key] for key in state if key.startswith(("recharge_limit", "discharge_limit"))}
        value = build_charge_limits_value(limits, recharge=recharge, discharge=discharge)
        await self._write(KEY_CHARGE_LIMITS, value)

    async def async_set_reserve(self, *, enabled: bool | None = None, percent: int | None = None) -> None:
        """Switch or level the backup reserve."""
        state = await self._read(KEY_ENERGY_STORAGE)
        current = bytes.fromhex(state.get("raw_key_06", ""))
        value = build_reserve_value(current, enabled=enabled, percent=percent)
        await self._write(KEY_ENERGY_STORAGE, value)

    async def async_set_eco(self, **changes: Any) -> None:
        """Change one Energy Saver field."""
        state = await self._read(KEY_ECO_MODE)
        current = bytes.fromhex(state.get("raw_key_18", ""))
        if len(current) < 86:
            raise DjiPowerError("station reported no usable Energy Saver record")
        value = build_eco_value(current, **changes)
        await self._write(KEY_ECO_MODE, value)

    async def async_set_display(self, **changes: Any) -> None:
        """Change screen/device/AC timeouts or the temperature unit."""
        state = await self._read(KEY_DISPLAY)
        current = bytes.fromhex(state.get("raw_key_0c", ""))
        if len(current) < 8:
            raise DjiPowerError("station reported no usable display record")
        value = build_display_value(current, **changes)
        await self._write(KEY_DISPLAY, value)

    async def async_set_time_periods(self, periods: object) -> None:
        """Replace the electricity price schedule."""
        value = build_time_periods_value(periods)
        await self._write(KEY_TIME_PERIODS, value)

    async def async_set_lamp(self, *, state: str, brightness: int | None = None) -> None:
        """Switch the station lamp and optionally set its brightness."""
        await self._write(KEY_LAMP, build_lamp_value(state=state, brightness=brightness))

    async def async_set_car_charger(self, identity: tuple[int, int, int], **changes: Any) -> None:
        """Change one car-charger switch, mode or numeric setting."""
        from .protocol import edit_car_charger_value

        state = await self._read(KEY_CAR_CHARGERS)
        current = bytes.fromhex(state.get("raw_key_0a", ""))
        value = edit_car_charger_value(current, identity, **changes)
        await self._write(KEY_CAR_CHARGERS, value)
