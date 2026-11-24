"""Shared entity base for the DJI Power BLE integration."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import DjiPowerCoordinator
from .duml import model_name


class DjiPowerEntity(CoordinatorEntity[DjiPowerCoordinator]):
    """Base entity bound to one station."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: DjiPowerCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._key = key
        self._attr_unique_id = f"{coordinator.client.address}_{key}"

    @property
    def device_info(self) -> DeviceInfo:
        """Group every entity under one station device."""
        client = self.coordinator.client
        return DeviceInfo(
            identifiers={(DOMAIN, client.address)},
            manufacturer=MANUFACTURER,
            model=model_name(client.model_code),
            name=client.name or model_name(client.model_code),
            serial_number=client.sn or client.address,
        )

    @property
    def available(self) -> bool:
        """Entities follow the coordinator's connection state."""
        return self.coordinator.last_update_success


def hide_by_default(entity: DjiPowerEntity) -> DjiPowerEntity:
    """Create the entity but leave it disabled so unsupported rows stay hidden."""
    entity._attr_entity_registry_enabled_default = False
    return entity
