"""DJI Power BLE integration setup.

Licensed under the DJI Power (BLE) Integration License 1.0: personal,
non-commercial use only. See the LICENSE file at the repository root.
"""


from __future__ import annotations

import logging

from homeassistant.components.bluetooth import async_ble_device_from_address
from homeassistant.config_entries import SOURCE_BLUETOOTH, ConfigEntry
from homeassistant.const import CONF_ADDRESS, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .client import DjiPowerAuthError, DjiPowerClient, DjiPowerConnectionError
from .const import DEFAULT_POLL_INTERVAL, DOMAIN, normalise_address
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


def _async_dismiss_stale_discoveries(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Abort discovery flows that are still open for a station already configured.

    Home Assistant keeps a discovery flow alive until someone answers it, so a
    card created before the entry existed (or one created with an address in a
    different case) keeps coming back. Matching is done on the normalised
    address so ``aa:bb`` and ``AA:BB`` are the same station.
    """
    configured = normalise_address(entry.data.get(CONF_ADDRESS))
    if not configured:
        return
    for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
        context = flow.get("context") or {}
        if context.get("source") != SOURCE_BLUETOOTH:
            continue
        seen = normalise_address(context.get("unique_id"))
        if seen and seen == configured:
            _LOGGER.debug("Dismissing stale discovery flow for %s", configured)
            hass.config_entries.flow.async_abort(flow["flow_id"])


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up one DJI Power station."""
    _async_dismiss_stale_discoveries(hass, entry)
    address: str = entry.data[CONF_ADDRESS]
    client = DjiPowerClient(
        address,
        pair_key=entry.data[CONF_PAIR_KEY],
        model_code=entry.data.get(CONF_MODEL),
        name=entry.title,
        sn=entry.data.get("sn"),
        ble_device=async_ble_device_from_address(hass, address, connectable=True),
    )

    # NOTE: bleak_retry_connector needs a real BLEDevice (it touches .details on
    # Linux), so a bare MAC string cannot be used. The coordinator re-reads the
    # cached device from the bluetooth manager before every connect attempt, and
    # the client refuses to connect until an adapter has actually seen the
    # station, which turns an AttributeError crash into a normal retry.
    coordinator = DjiPowerCoordinator(
        hass, entry, client, entry.options.get("poll_interval", DEFAULT_POLL_INTERVAL)
    )
    await coordinator.inventory.async_load()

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

    # Only publish the coordinator once the link is up, so a retrying setup
    # cannot leave a half-initialised object behind in hass.data.
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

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
