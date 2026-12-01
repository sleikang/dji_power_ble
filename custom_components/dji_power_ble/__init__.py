"""DJI Power BLE integration setup.

Licensed under the DJI Power (BLE) Integration License 1.0: personal,
non-commercial use only. See the LICENSE file at the repository root.
"""


from __future__ import annotations

import logging

from homeassistant.components.bluetooth import async_ble_device_from_address
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .client import DjiPowerAuthError, DjiPowerClient, DjiPowerConnectionError
from .const import DEFAULT_POLL_INTERVAL, DOMAIN
from .coordinator import DjiPowerCoordinator
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.BUTTON,
]

CONF_PAIR_KEY = "pair_key"
CONF_MODEL = "model"


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up one DJI Power station."""
    address: str = entry.data[CONF_ADDRESS]
    client = DjiPowerClient(
        address,
        pair_key=entry.data[CONF_PAIR_KEY],
        model_code=entry.data.get(CONF_MODEL),
        name=entry.title,
        sn=entry.data.get("sn"),
        ble_device=async_ble_device_from_address(hass, address, connectable=True),
    )
    coordinator = DjiPowerCoordinator(
        hass, entry, client, entry.options.get("poll_interval", DEFAULT_POLL_INTERVAL)
    )
    await coordinator.inventory.async_load()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryAuthFailed:
        raise
    except DjiPowerAuthError as error:
        raise ConfigEntryAuthFailed(str(error)) from error
    except DjiPowerConnectionError as error:
        await client.async_disconnect()
        raise ConfigEntryNotReady(str(error)) from error
    except Exception as error:  # noqa: BLE001 - surface every setup failure as retry
        await client.async_disconnect()
        raise ConfigEntryNotReady(str(error)) from error

    await coordinator.async_discover_capabilities()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await async_setup_services(hass)

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload when options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload the entry and disconnect the station."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator: DjiPowerCoordinator | None = hass.data[DOMAIN].pop(entry.entry_id, None)
        if coordinator is not None:
            await coordinator.async_shutdown()
            await coordinator.client.async_disconnect()
            await coordinator.inventory.async_flush()
    return unload_ok
