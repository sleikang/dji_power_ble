"""Diagnostics download for DJI Power stations."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .coordinator import DjiPowerCoordinator


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Expose connection metadata and protocol state without private identifiers."""
    coordinator: DjiPowerCoordinator = hass.data[DOMAIN][entry.entry_id]
    data = dict(coordinator.data or {})
    data.pop("expansion_batteries", None)
    data.pop("accessories", None)
    return {
        "entry": {
            "title": entry.title,
            "unique_id": entry.unique_id,
            "stored_address": entry.data.get(CONF_ADDRESS),
            "discovery_keys": [
                {"domain": key.domain, "key": key.key, "version": key.version}
                for keys in entry.discovery_keys.values()
                for key in keys
            ],
        },
        "address": coordinator.client.address,
        "model_code": coordinator.client.model_code,
        "connected": coordinator.client.is_connected,
        "last_update_success": coordinator.last_update_success,
        "state": data,
    }
