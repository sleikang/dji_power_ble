"""Buttons for DJI Power stations."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import DjiPowerCoordinator
from .entity import DjiPowerEntity


class DjiReconnectButton(DjiPowerEntity, ButtonEntity):
    """Drop the link and re-run authentication (use after a power cycle)."""

    _attr_name = "重新连接"
    _attr_icon = "mdi:bluetooth-connect"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: DjiPowerCoordinator) -> None:
        super().__init__(coordinator, "reconnect")

    async def async_press(self) -> None:
        await self.coordinator.client.async_reconnect()
        await self.coordinator.async_request_refresh()


class DjiRefreshButton(DjiPowerEntity, ButtonEntity):
    """Force a configuration poll."""

    _attr_name = "立即刷新"
    _attr_icon = "mdi:refresh"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: DjiPowerCoordinator) -> None:
        super().__init__(coordinator, "refresh")

    async def async_press(self) -> None:
        await self.coordinator.async_request_refresh()


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: DjiPowerCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([DjiRefreshButton(coordinator), DjiReconnectButton(coordinator)])
