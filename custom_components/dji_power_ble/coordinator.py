"""Data coordination for DJI Power stations."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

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
)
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
        self, hass: HomeAssistant, client: DjiPowerClient, scan_interval: int = DEFAULT_POLL_INTERVAL
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN} {client.address}",
            update_interval=timedelta(seconds=scan_interval),
        )
        self.client = client
        self._unsub = client.add_listener(self._handle_push)
        client.add_hms_listener(self._handle_hms)
        self._poll_count = 0

    async def async_shutdown(self) -> None:
        """Detach listeners and stop the coordinator."""
        self._unsub()
        await super().async_shutdown()

    # -- push handling -----------------------------------------------------
    def capability(self, name: str) -> bool:
        """Whether the station reports this hardware block or feature.

        Decided once after setup, from the initial snapshot: ports and
        accessories that never appear are hardware the station does not have,
        so their entities are not created (or stay hidden by default).
        """
        data = self.data or {}
        if name.startswith("port:"):
            kind = name.split(":", 1)[1]
            return any(str(item.get("type")) == kind for item in data.get("interfaces") or [])
        if name.startswith("accessory:"):
            form = name.split(":", 1)[1]
            return any(
                row.get("form") == form
                for interface in data.get("interfaces") or []
                for row in interface.get("accessory_inputs") or []
            )
        if name == "reserve":
            return bool(data.get("reserve_available"))
        if name == "lamp":
            return data.get("lamp") is not None
        if name == "rules":
            return bool(data.get("station_rules"))
        if name == "eco":
            return bool(data.get("eco_available"))
        if name == "meter":
            return data.get("meter_phase") is not None
        if name == "charge_limit":
            return bool(data.get("charge_limits_valid"))
        if name == "expansion":
            return bool(data.get("expansion_batteries"))
        return True

    def _handle_push(self, update: dict[str, Any]) -> None:
        merged = dict(self.data or {})
        merged.update(update)
        self.async_set_updated_data(merged)

    def _handle_hms(self, raw: str) -> None:
        merged = dict(self.data or {})
        merged["hms_raw"] = raw
        self.async_set_updated_data(merged)

    # -- polling -----------------------------------------------------------
    async def _async_update_data(self) -> dict[str, Any]:
        try:
            if not self.client.is_connected:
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
